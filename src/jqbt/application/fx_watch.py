"""値段の常時の見張り（I/O なし）。機械的な条件に当たったときだけ、判断の回（AI を含む）を起こす。

AI を毎回呼ぶのは高く遅いので、見張りは機械的に行い、何かが起きたときだけ判断させる。

## 起こす条件（どれか1つ）

  * 急変: ある通貨ペアが ``window_minutes`` 分で ``move_pips`` 以上動いた
  * 建玉が損切り・利確に近づいた: あと ``near_pips`` 以内
  * 建玉の見直し（実際の建玉）: 含み損が損切りまでの1/3・2/3、含み益が利確までの1/3・2/3に達した（線ごとに1回）
  * 予想から外れた（建てたときの予想 thesis がある建玉）: 根拠が崩れる値段（invalidation_price）を越えた、
    保有の目安の半分たっても目標（target_price）までの1/4も進んでいない、保有の目安が過ぎても目標に届いていない
  * 含み益の目減り: 含み益の最高が ``giveback_min_pips`` 以上になったあと、その ``giveback_fraction`` を失った
    （せっかくの利益が、知らないうちに消えないように）
  * 市場の時間帯の切り替わり: ``session_times``（日本時間。ロンドン・ニューヨークの始まり）

## 起こさないとき（判断の回が重なると、記録が壊れるため）

  * 直前に起こしてから ``cooldown_minutes`` 分たっていない
  * 定期の回（5分ごと）の前後 ``scheduled_guard_minutes`` 分
"""

from __future__ import annotations

import asyncio
import datetime as dt
from collections import deque
from dataclasses import dataclass, field


@dataclass(frozen=True)
class WatchConfig:
    move_pips: float = 15.0
    window_minutes: int = 5
    near_pips: float = 3.0
    #: 冬時間（11月〜3月）の目安。ロンドン 17:00、ニューヨーク 22:00
    session_times: tuple[str, ...] = ("17:00", "22:00")
    #: 判断の回が重ならないための間（1回は40秒ほど）。短いほど、必要なときにすぐ AI を呼べる
    cooldown_minutes: int = 2
    #: 定期の回の間隔と、その前後で起こさない時間（定期の回と重ならないように）
    scheduled_every_minutes: int = 5
    scheduled_guard_minutes: int = 1
    #: 建玉の見直し: 含み損が損切りまでの幅のこの割合に達したら、含み益が利確までの幅のこの割合に達したら、
    #: それぞれ1回ずつ AI を起こして「今から建てるか」で見直させる（損切り・利確に任せきりにしない）
    review_loss_fractions: tuple[float, ...] = (1 / 3, 2 / 3)
    review_gain_fractions: tuple[float, ...] = (1 / 3, 2 / 3)
    #: 含み益の最高がこれ以上になってから、その割合を失ったら起こす（最高を更新したら、また起こせる）
    giveback_min_pips: float = 5.0
    giveback_fraction: float = 0.4
    pip: float = 0.01


@dataclass
class PriceHistory:
    """通貨ペアごとの直近の仲値（時刻つき）。``window_minutes`` より古いものは捨てる。"""

    window: dt.timedelta
    points: dict[str, deque] = field(default_factory=dict)

    def add(self, symbol: str, at: dt.datetime, mid: float) -> None:
        q = self.points.setdefault(symbol, deque())
        q.append((at, mid))
        while q and at - q[0][0] > self.window:
            q.popleft()

    def move_pips(self, symbol: str, pip: float) -> float:
        """窓の中の一番古い値から今までの動き（pips、符号つき）。"""
        q = self.points.get(symbol)
        if not q or len(q) < 2:
            return 0.0
        return (q[-1][1] - q[0][1]) / pip

    def last(self, symbol: str) -> float | None:
        q = self.points.get(symbol)
        return q[-1][1] if q else None


def reason_to_wake(
    now: dt.datetime,
    history: PriceHistory,
    positions: list[dict],
    config: WatchConfig,
    *,
    last_wake: dt.datetime | None,
    fired_sessions: set[str],
    peaks: dict[str, float] | None = None,
) -> str:
    """判断の回を起こす理由（無ければ空）。``now`` は日本時間。``peaks`` は建玉ごとの含み益の最高（呼び出し側が持つ）。"""
    if peaks is not None:  # 含み益の最高は、起こさない間も毎回更新する
        for p in positions:
            unrealized = unrealized_pips(p, history.last(p["symbol"]), config)
            if unrealized is not None:
                key = position_key(p)
                peaks[key] = max(peaks.get(key, unrealized), unrealized)
    if last_wake and now - last_wake < dt.timedelta(minutes=config.cooldown_minutes):
        return ""
    minute = now.minute % config.scheduled_every_minutes
    if minute < config.scheduled_guard_minutes or minute >= config.scheduled_every_minutes - config.scheduled_guard_minutes:
        return ""  # 定期の回が近い
    for symbol in history.points:
        move = history.move_pips(symbol, config.pip)
        if abs(move) >= config.move_pips:
            return f"急変: {symbol} が {config.window_minutes}分で {move:+.1f} pips"
    for p in positions:
        price = history.last(p["symbol"])
        if price is None:
            continue
        for label, level in (("損切り", p.get("stop")), ("利確", p.get("take"))):
            if level is not None and abs(price - level) / config.pip <= config.near_pips:
                return f"{p['account']} の建玉が{label}（{level}）まで {abs(price - level) / config.pip:.1f} pips"
    for p in positions:
        if p.get("managed") == "rules":  # 決まりが決済を持つ建玉は、利益を守る線だけ見る（AI に考え直させない）
            reason = exit_level_reason(p, history.last(p["symbol"]), fired_sessions)
            if reason:
                return reason
            continue
        review = review_reason(p, history.last(p["symbol"]), config, fired_sessions)
        if review:
            return review
        thesis = thesis_reason(p, history.last(p["symbol"]), now, config, fired_sessions)
        if thesis:
            return thesis
        giveback = giveback_reason(p, history.last(p["symbol"]), config, peaks or {}, fired_sessions)
        if giveback:
            return giveback
    key = f"{now:%Y-%m-%d} "
    for hhmm in config.session_times:
        if f"{now:%H:%M}" >= hhmm and key + hhmm not in fired_sessions and now.weekday() < 5:
            start = now.replace(hour=int(hhmm[:2]), minute=int(hhmm[3:]), second=0, microsecond=0)
            if now - start < dt.timedelta(minutes=10):
                fired_sessions.add(key + hhmm)
                return f"時間帯の切り替わり（{hhmm}）"
    return ""


def position_key(p: dict) -> str:
    return f"{p.get('account')} {p.get('opened_at')}"


def unrealized_pips(p: dict, price: float | None, config: WatchConfig) -> float | None:
    side = {"BUY": 1, "SELL": -1}.get(p.get("side", ""))
    if price is None or side is None or p.get("price") is None:
        return None
    return side * (price - p["price"]) / config.pip


def thesis_check(p: dict, price: float | None, now: dt.datetime, config: WatchConfig) -> list[tuple[str, bool]]:
    """建てたときの予想（根拠が崩れる値段・目標・保有の目安）に照らした確認。(名前, 外れたか) の並び。"""
    t = p.get("thesis") or {}
    side = {"BUY": 1, "SELL": -1}.get(p.get("side", ""))
    if price is None or side is None or p.get("price") is None:
        return []
    checks = []
    if t.get("invalidation_price"):
        checks.append((f"根拠が崩れる値段（{t['invalidation_price']}）を越えた", side * (price - t["invalidation_price"]) <= 0))
    try:
        opened = dt.datetime.fromisoformat(str(p.get("opened_at")))
    except ValueError:
        opened = None
    target, hold = t.get("target_price"), t.get("hold_minutes")
    if target and hold and opened and side * (target - p["price"]) > 0:
        elapsed = (now - opened).total_seconds() / 60 / hold
        progress = side * (price - p["price"]) / (side * (target - p["price"]))
        checks.append((f"保有の目安（{hold:.0f}分）の半分たっても、目標（{target}）までの{progress:.0%}しか進んでいない",
                       elapsed >= 0.5 and progress < 0.25))
        checks.append((f"保有の目安（{hold:.0f}分）が過ぎても、目標（{target}）に届いていない", elapsed >= 1 and progress < 1))
    return checks


def thesis_reason(p: dict, price: float | None, now: dt.datetime, config: WatchConfig, fired: set[str]) -> str:
    """予想から外れたら、その理由（確認ごとに1回）。"""
    for label, off in thesis_check(p, price, now, config):
        key = f"thesis {position_key(p)} {label.split('（')[0]}"
        if off and key not in fired:
            fired.add(key)
            return f"予想から外れた: {p['account']} の建玉が{label}。根拠と予想が生きているか判断し直す"
    return ""


def giveback_reason(p: dict, price: float | None, config: WatchConfig, peaks: dict[str, float], fired: set[str]) -> str:
    """含み益の最高から ``giveback_fraction`` を失ったら、その理由（最高の値ごとに1回）。"""
    unrealized = unrealized_pips(p, price, config)
    peak = peaks.get(position_key(p))
    if unrealized is None or peak is None or peak < config.giveback_min_pips:
        return ""
    key = f"giveback {position_key(p)} {peak:.1f}"
    if unrealized <= peak * (1 - config.giveback_fraction) and key not in fired:
        fired.add(key)
        return (f"含み益の目減り: {p['account']} の建玉が最高 {peak:+.1f} pips から {unrealized:+.1f} pips に減った。"
                "利益を守るか、持ち続けるかを判断し直す")
    return ""


def exit_level_reason(p: dict, price: float | None, fired: set[str]) -> str:
    """決まりの「利益を守る線」（``exit_level``）を割ったら、その理由（線ごとに1回）。"""
    level, side = p.get("exit_level"), {"BUY": 1, "SELL": -1}.get(p.get("side", ""))
    if price is None or level is None or side is None:
        return ""
    key = f"exit {p.get('account')} {p.get('opened_at')} {level}"
    if side * (price - level) <= 0 and key not in fired:
        fired.add(key)
        return f"決まりの決済の線: {p['account']} の建玉が利益を守る線（{level}）を割った"
    return ""


def review_levels(p: dict, config: WatchConfig) -> list[tuple[str, float]]:
    """建玉の見直しの線（名前・値段）。建値・向き・損切り（利確）が分かる建玉だけ。"""
    entry, side = p.get("price"), {"BUY": 1, "SELL": -1}.get(p.get("side", ""))
    if entry is None or side is None:
        return []
    levels = []
    if p.get("stop") is not None:
        width = abs(entry - p["stop"])
        levels += [(f"含み損が損切りまでの{f:.0%}", entry - side * width * f) for f in config.review_loss_fractions]
    if p.get("take") is not None:
        width = abs(p["take"] - entry)
        levels += [(f"含み益が利確までの{f:.0%}", entry + side * width * f) for f in config.review_gain_fractions]
    return levels


def review_reason(p: dict, price: float | None, config: WatchConfig, fired: set[str]) -> str:
    """建玉が見直しの線を越えたら、その理由（線ごとに1回だけ）。"""
    if price is None:
        return ""
    side = {"BUY": 1, "SELL": -1}.get(p.get("side", ""), 0)
    for label, level in review_levels(p, config):
        key = f"review {p.get('account')} {p.get('opened_at')} {label}"
        crossed = (side * (price - level) <= 0) if "損" in label else (side * (price - level) >= 0)
        if crossed and key not in fired:
            fired.add(key)
            pips = side * (price - p["price"]) / config.pip
            return f"見直し: {p['account']} の建玉の{label}に達した（{pips:+.1f} pips）。今から建てるかで判断し直す"
    return ""


def watch_snapshot(now: dt.datetime, history: PriceHistory, positions: list[dict], config: WatchConfig, *,
                   last_wake: dt.datetime | None, fired_sessions: set[str], peaks: dict[str, float] | None = None) -> dict:
    """今なにを見張っていて、判断を起こす線まであとどれくらいか（画面に出す）。``reason_to_wake`` と同じ線を使う。"""
    symbols = {}
    for symbol in sorted(history.points):
        move = history.move_pips(symbol, config.pip)
        symbols[symbol] = {"price": history.last(symbol), "move_pips": round(move, 1),
                           "to_wake_pips": round(max(0.0, config.move_pips - abs(move)), 1)}
    watched = []
    for p in positions:
        price = history.last(p["symbol"])
        row = {"venue": p.get("venue"), "account": p.get("account"), "symbol": p["symbol"],
               "stop": p.get("stop"), "take": p.get("take")}
        if price is not None:
            for key, level in (("pips_to_stop", p.get("stop")), ("pips_to_take", p.get("take"))):
                if level is not None:
                    row[key] = round(abs(price - level) / config.pip, 1)
            if p.get("price") is not None and p.get("side") in ("BUY", "SELL"):
                row["unrealized_pips"] = round((1 if p["side"] == "BUY" else -1) * (price - p["price"]) / config.pip, 1)
            peak = (peaks or {}).get(position_key(p))
            if peak is not None and peak >= config.giveback_min_pips:
                row["peak_pips"] = round(peak, 1)
                row["giveback_at_pips"] = round(peak * (1 - config.giveback_fraction), 1)
        row["thesis"] = p.get("thesis") or None
        if p.get("managed") == "rules":
            row["managed"], row["exit_level"], row["reviews"] = "rules", p.get("exit_level"), []
        else:
            row["reviews"] = [{"label": label, "price": round(level, 3),
                               "done": f"review {p.get('account')} {p.get('opened_at')} {label}" in fired_sessions}
                              for label, level in review_levels(p, config)]
        watched.append(row)
    upcoming = [h for h in config.session_times if f"{now:%H:%M}" < h and f"{now:%Y-%m-%d} {h}" not in fired_sessions]
    cooldown_until = last_wake + dt.timedelta(minutes=config.cooldown_minutes) if last_wake else None
    return {
        "at": now.isoformat(timespec="seconds"),
        "rules": {"move_pips": config.move_pips, "window_minutes": config.window_minutes, "near_pips": config.near_pips,
                  "giveback_min_pips": config.giveback_min_pips, "giveback_fraction": config.giveback_fraction,
                  "session_times": list(config.session_times), "cooldown_minutes": config.cooldown_minutes},
        "symbols": symbols, "positions": watched,
        "next_session": upcoming[0] if upcoming and now.weekday() < 5 else None,
        "cooldown_until": cooldown_until.isoformat(timespec="seconds") if cooldown_until and cooldown_until > now else None,
    }


# --- 配信が黙って途切れたのに気づく ------------------------------------------------
#: この秒数、値段が1つも届かなければ、接続が死んでいるとみなしてつなぎ直す。
#: 市場が開いている間、値段は1秒に約10回届く。週末は届かないので数分ごとにつなぎ直すが、害は無い。
#: （2026-11-08 04:32 に配信が黙って途切れ、月曜の市場が開いても待ち続けた。随時判断・定期判断・生きている印が止まった）
SILENCE_SECONDS = 120


class SilentFeed(Exception):
    """値段が長く届かない（接続が相手側で切れたのに、こちらでは開いたままに見える）。"""


async def next_message(ws, timeout: float = SILENCE_SECONDS):
    """次の値段を待つ。``timeout`` 秒届かなければ ``SilentFeed``。"""
    try:
        return await asyncio.wait_for(ws.recv(), timeout=timeout)
    except asyncio.TimeoutError:
        raise SilentFeed(f"{timeout:.0f}秒、値段が届かない") from None
