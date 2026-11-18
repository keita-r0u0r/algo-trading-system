"""異常をメールで知らせる（I/O なし）。いつ・何を知らせるかだけを決める。

見張り役が5分ごとに健康診断（application/fx_health.py）を回し、ここで決めた知らせを、決まった印（``MARKER``）を付けて
ログに書く。Cloud Monitoring がその印を見つけてメールを送る（infra/main.tf の通知）。

  * 異常（bad）になったら知らせる。続いている間は ``REPEAT`` ごとにもう一度
  * 異常が消えたら「直った」と1度だけ知らせる
  * 利用者が自分で入れたキルスイッチは、続いていてもくり返さない

（2026-11-17〜18: 未同意の規約で注文が13時間はじかれたが、画面を開くまで誰も気づけなかった）
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from typing import Any, Sequence

#: ログの印。Cloud Monitoring の通知はこの文字列で探す（変えるときは infra/main.tf も）
MARKER = "JQBT_ALERT"
#: 見張り役が生きている印。これが途絶えたら Cloud Monitoring が知らせる（infra/main.tf）
HEARTBEAT = "JQBT_HEARTBEAT"
#: 異常が続いている間、もう一度知らせる間隔
REPEAT = dt.timedelta(hours=1)
#: くり返さない（利用者が自分で入れた状態）
NO_REPEAT = {"自動売買"}


@dataclass(frozen=True)
class Alert:
    key: str
    kind: str  # "異常" / "直った"
    text: str


def alerts_to_send(findings: Sequence[Any], sent: dict[str, str], now: dt.datetime,
                   repeat: dt.timedelta = REPEAT) -> tuple[list[Alert], dict[str, str]]:
    """今回送る知らせと、新しい「送った記録」（異常の名前 → 最後に送った時刻）。"""
    out: list[Alert] = []
    bad = {f.name: f for f in findings if f.state == "bad"}
    new_sent: dict[str, str] = {}
    for name, f in bad.items():
        last = sent.get(name)
        due = last is None or (name not in NO_REPEAT and now - dt.datetime.fromisoformat(last) >= repeat)
        if due:
            body = f"{f.text}。影響: {f.impact or '—'}。やること: {f.action or '—'}"
            out.append(Alert(name, "異常", body))
            new_sent[name] = now.isoformat(timespec="seconds")
        else:
            new_sent[name] = last
    for name in sent:
        if name not in bad:
            out.append(Alert(name, "直った", "異常が消えた（健康診断で正常に戻った）"))
    return out, new_sent


def log_line(alert: Alert) -> str:
    """ログに書く1行。Cloud Monitoring のメールの本文に、この行がそのまま入る。"""
    return f"{MARKER} [{alert.kind}] {alert.key}: {alert.text}"


def log_lines(alerts: Sequence[Alert]) -> list[str]:
    """1回の健康診断の知らせを1行にまとめる（Cloud Monitoring のメールは5分に1通までなので、分けると落ちる）。"""
    if not alerts:
        return []
    return [f"{MARKER} " + " ／ ".join(f"[{a.kind}] {a.key}: {a.text}" for a in alerts)]
