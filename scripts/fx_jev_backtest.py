"""Jev の過去の検証（本番と同じ部品で、過去の1分足を1時間ごとに再現する）。

  GCP_PROJECT=... python scripts/fx_jev_backtest.py --start 2025-10-01 --end 2026-10-29

  * 建てるか: 市場が開いている毎時0分に、本番と同じ材料（特徴量）で Jev に4時間の見込みを聞く（entry_questions）。
    答えの読み方・損切り幅・利確・決済の手法も本番と同じ（application/fx_jev.py・fx_setups.py）
  * 持っている間: 1分足で GMO 側の損切り・利確を、5分ごとに決済の手法の線と時間切れ（exit_check）を確かめる。
    Jev に「持つ理由が無くなったか」を聞くのは **1時間ごと**（本番は5分ごと。料金を抑えるため）
  * 本番と違うところ: 経済指標の予定とメモは渡さない（過去の分が無い）。日足の終値も渡さない（本番も AI を止めている間は渡していない）
  * 約定: 建てるのは次の1分足の始値（仲値）に、スプレッドの半分を足した値段。損切り・利確は置いた値段ちょうどで約定したことにする
  * Jev の答えは state/research/jev_bt/answers.jsonl に残す（やり直しても、もう一度は呼ばない）。使った料金は usage.jsonl

結果: state/research/jev_bt/trades.json（1回ずつ）と、R の集計（リスクの段階・月・通貨ペア・向き・相場の流れの強さ・決済の手法）。
"""

from __future__ import annotations

import argparse
import collections
import datetime as dt
import json
import statistics as st
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from jqbt.application import fx_features, fx_jev, fx_setups  # noqa: E402
from jqbt.application.fx_health import market_open  # noqa: E402
from jqbt.infrastructure.gmo_fx_store import to_engine  # noqa: E402

JST = dt.timezone(dt.timedelta(hours=9))
SYMBOLS = ("USD_JPY", "EUR_JPY", "GBP_JPY", "AUD_JPY")
PIP = 0.01
OUT = ROOT / "state" / "research" / "jev_bt"
RULES = fx_jev.JevRules()
HARNESS = fx_setups.HarnessRules()


def load_bars(symbol: str, start: dt.date, end: dt.date) -> pd.DataFrame:
    frames = []
    for path in sorted((ROOT / "data" / "fx" / "gmo" / symbol / "1min").glob("*.parquet")):
        day = dt.datetime.strptime(path.stem, "%Y%m%d").date()
        if start <= day <= end:
            frames.append(pd.read_parquet(path).assign(session=day))
    return to_engine(pd.concat(frames)).sort_index()


class Answers:
    """Jev の答えの保存（時刻と問いの種類で引く）。"""

    def __init__(self, path: Path, client) -> None:
        self.path, self.client, self.lock = path, client, threading.Lock()
        self.cache: dict[str, dict] = {}
        if path.exists():
            for line in path.read_text(encoding="utf-8").splitlines():
                row = json.loads(line)
                self.cache[row["key"]] = row["response"]

    def ask(self, key: str, state: dict, questions: dict) -> dict:
        if key in self.cache:
            return self.cache[key]
        response = self.client.ask(clean(state), questions)
        with self.lock:
            self.cache[key] = response
            with self.path.open("a", encoding="utf-8") as f:
                f.write(json.dumps({"key": key, "response": response}, ensure_ascii=False) + "\n")
            with (self.path.parent / "usage.jsonl").open("a", encoding="utf-8") as f:
                f.write(json.dumps({"key": key, **(response.get("usage") or {})}) + "\n")
        return response


def clean(value):
    """過去のデータの欠けで出る NaN・無限大を、値なし（None）にする（JSON で送れないため）。"""
    if isinstance(value, float) and (value != value or value in (float("inf"), float("-inf"))):
        return None
    if isinstance(value, dict):
        return {k: clean(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [clean(v) for v in value]
    return value


def features_at(bars: dict[str, pd.DataFrame], now: dt.datetime) -> dict[str, dict]:
    stamp = pd.Timestamp(now.replace(tzinfo=None))
    out = {}
    for sym, b in bars.items():
        window = b[(b.index > stamp - pd.Timedelta(days=7)) & (b.index <= stamp)]
        if len(window) > 300:
            out[sym] = fx_features.market_features(window, now)
    return out


def hours(start: dt.date, end: dt.date) -> list[dt.datetime]:
    t = dt.datetime.combine(start, dt.time(0), JST)
    stop = dt.datetime.combine(end, dt.time(23), JST)
    out = []
    while t <= stop:
        if market_open(t):
            out.append(t)
        t += dt.timedelta(hours=1)
    return out


def regime(f: dict) -> float | None:
    """建てた時点の流れの強さ（4時間の動き ÷ ふだんの揺れ の絶対値）。"""
    try:
        return abs(float(f["moves"]["4h"]["noise_ratio"]))
    except (KeyError, TypeError, ValueError):
        return None


def simulate(bars, times, answers) -> list[dict]:
    trades: list[dict] = []
    i = 0
    while i < len(times):
        now = times[i]
        feats = features_at(bars, now)
        if not feats:
            i += 1
            continue
        try:
            entry = fx_jev.read_entry(answers.ask(f"entry:{now.isoformat()}", fx_jev.market_state(feats, [], []),
                                                  fx_jev.entry_questions(list(feats))), RULES)
        except Exception as exc:  # noqa: BLE001  聞けなかった時刻は見送る（本番も、聞けなければ建てない）
            print(f"  {now:%m-%d %H:%M} 建てるかを聞けなかった: {type(exc).__name__}", flush=True)
            i += 1
            continue
        if not entry["open"] or entry["symbol"] not in feats:
            i += 1
            continue
        sym, side, f = entry["symbol"], entry["side"], feats[entry["symbol"]]
        stop = fx_jev.stop_pips(fx_setups._get(f, "timeframes", "1h", "atr_pips"), RULES)
        take = round(stop * HARNESS.exits.take_for(entry["exit_method"]), 1)
        b = bars[sym]
        after = b[b.index > pd.Timestamp(now.replace(tzinfo=None))]
        if after.empty:
            break
        first = after.iloc[0]
        fill = float(first["open"]) + side * float(first["spread"]) / 2 * PIP
        stop_px = fill - side * stop * PIP
        take_px = fill + side * take * PIP if take else None
        opened = now
        exit_px = exit_at = reason = None
        hour_feats = f
        for stamp, row in after.iterrows():
            t = stamp.to_pydatetime().replace(tzinfo=JST)
            half = float(row["spread"]) / 2 * PIP
            worst = (row["low"] - half) if side > 0 else (row["high"] + half)  # 決済側の値段で、いちばん不利
            best = (row["high"] - half) if side > 0 else (row["low"] + half)
            if side * (worst - stop_px) <= 0:
                exit_px, exit_at, reason = stop_px, t, "損切り"
                break
            if take_px is not None and side * (best - take_px) >= 0:
                exit_px, exit_at, reason = take_px, t, "利確"
                break
            close_px = float(row["close"]) - side * half
            if t.minute == 0:
                hour_feats = features_at({sym: b}, t).get(sym, hour_feats)
                pos = {"symbol": sym, "side": "long" if side > 0 else "short",
                       "unrealized_pips": round(side * (float(row["close"]) - fill) / PIP, 1),
                       "minutes_held": int((t - opened).total_seconds() // 60)}
                all_feats = features_at(bars, t)
                try:
                    close, prob = fx_jev.read_hold(answers.ask(f"hold:{opened.isoformat()}:{t.isoformat()}",
                                                               fx_jev.market_state(all_feats, [], [], pos),
                                                               fx_jev.hold_questions()), RULES)
                except Exception:  # noqa: BLE001  聞けなければ持ち続ける（本番も、機械の線と損切りは効いている）
                    close, prob = False, None
                if close:
                    exit_px, exit_at, reason = close_px, t, f"Jev（{prob:.0%}）"
                    break
            if t.minute % 5 == 0:
                window = b[(b.index > stamp - pd.Timedelta(days=7)) & (b.index <= stamp)]
                check = fx_setups.exit_check(side=side, entry_price=fill, stop_pips=stop, price=float(row["close"]),
                                             bars=window, opened_at=opened, now=t, f=hour_feats,
                                             method=entry["exit_method"], trend_exit=False,
                                             rules=fx_setups.HarnessRules(hold_minutes=RULES.hold_minutes))
                if check.close:
                    exit_px, exit_at, reason = close_px, t, check.reason[:20]
                    break
        if exit_px is None:
            break
        r = side * (exit_px - fill) / PIP / stop
        trades.append({"at": now.isoformat(), "symbol": sym, "side": side, "risk": entry["risk_fraction"],
                       "exit_method": entry["exit_method"], "confidence": entry.get("confidence"),
                       "stop": stop, "R": round(r, 3), "exit": reason, "closed_at": exit_at.isoformat(),
                       "minutes": int((exit_at - opened).total_seconds() // 60), "trend": regime(f)})
        while i < len(times) and times[i] <= exit_at:
            i += 1
    return trades


def summarize(trades: list[dict]) -> None:
    def line(rows):
        rs = [t["R"] for t in rows]
        wins = [x for x in rs if x > 0]
        return (f"{len(rs):4d}回 勝率{len(wins) / len(rs):4.0%} 合計{sum(rs):+7.1f}R 平均{st.mean(rs):+.2f}R"
                if rs else "0回")

    print("全体", line(trades))
    for name, key in (("リスクの段階", lambda t: t["risk"]), ("月", lambda t: t["at"][:7]), ("通貨ペア", lambda t: t["symbol"]),
                      ("向き", lambda t: "買い" if t["side"] > 0 else "売り"), ("決済の手法", lambda t: t["exit_method"]),
                      ("流れの強さ(4h)", lambda t: "なし" if t["trend"] is None else
                       ("弱い<0.5" if t["trend"] < 0.5 else ("中0.5-1" if t["trend"] < 1 else "強い>=1"))),
                      ("閉じ方", lambda t: t["exit"].split("（")[0][:6])):
        groups = collections.defaultdict(list)
        for t in trades:
            groups[key(t)].append(t)
        print(f"-- {name}")
        for k in sorted(groups, key=str):
            print(f"   {str(k):12s} {line(groups[k])}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--start", default="2025-10-01")
    parser.add_argument("--end", default="2026-10-29")
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--prefetch", action="store_true", help="建てるかの問いを、先に全時刻ぶん並行して聞く")
    args = parser.parse_args()
    start, end = dt.date.fromisoformat(args.start), dt.date.fromisoformat(args.end)
    from jqbt.infrastructure.typesafe import jev_from_secrets

    client = jev_from_secrets()
    if client is None:
        raise SystemExit("Jev のキーが無い（GCP_PROJECT を設定し、gcloud のログインを確かめる）")
    OUT.mkdir(parents=True, exist_ok=True)
    answers = Answers(OUT / "answers.jsonl", client)
    bars = {s: load_bars(s, start - dt.timedelta(days=10), end + dt.timedelta(days=3)) for s in SYMBOLS}
    times = hours(start, end)
    print(f"{len(times)} 時刻（市場が開いている毎時0分）。保存済みの答え {len(answers.cache)}", flush=True)
    if args.prefetch:
        todo = [t for t in times if f"entry:{t.isoformat()}" not in answers.cache]

        def one(t):
            feats = features_at(bars, t)
            if feats:
                try:
                    answers.ask(f"entry:{t.isoformat()}", fx_jev.market_state(feats, [], []),
                                fx_jev.entry_questions(list(feats)))
                except Exception as exc:  # noqa: BLE001  1時刻の失敗で止めない（あとの順に流す回で、もう一度聞く）
                    print(f"  {t:%m-%d %H:%M} 聞けなかった: {type(exc).__name__}: {str(exc)[:120]}", flush=True)

        with ThreadPoolExecutor(args.workers) as pool:
            for k, _ in enumerate(pool.map(one, todo), 1):
                if k % 200 == 0:
                    print(f"  建てるかの問い {k}/{len(todo)}", flush=True)
    trades = simulate(bars, times, answers)
    (OUT / "trades.json").write_text(json.dumps(trades, ensure_ascii=False), encoding="utf-8")
    summarize(trades)
    usage = [json.loads(x) for x in (OUT / "usage.jsonl").read_text().splitlines()] if (OUT / "usage.jsonl").exists() else []
    from jqbt.application.fx_filter import jev_cost_usd

    print(f"Jev を呼んだ回数 {len(usage)}・料金 約 ${sum(jev_cost_usd(u) for u in usage):.2f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
