"""見張り役の見回り（I/O なし）。見張り役が固まったと見たら、自分で終了して起動し直してもらう。

見張り役は仮想マシンの systemd に ``Restart=always`` で動かしているので、プロセスが終われば15秒後に
コンテナごと起動し直す。ここでは「いつ終わるか」だけを決める（終わらせるのは scripts/fx_watch.py の見回りのスレッド）。

  * 値段が長く届かない（市場が開いている間だけ。週末は届かないのが正常）
  * 1回の判断が長く終わらない（GMOコインや AI への問い合わせが返ってこない）
  * 判断が長くできていない（市場が開いている間だけ）

起動してからしばらく（``grace``）は何もしない。外の障害で何度も起動し直すときも、1時間に数回までに収まる。
（2026-11-08 04:32 に配信が黙って途切れ、月曜の市場が開いても見張り役が待ち続けた。そのときは人が仮想マシンを再起動した）
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass


@dataclass(frozen=True)
class WatchdogConfig:
    #: 起動してから、見回りを始めるまで
    grace: dt.timedelta = dt.timedelta(minutes=10)
    #: 値段がこの長さ届かなければ（市場が開いている間）
    silent: dt.timedelta = dt.timedelta(minutes=3)
    #: 1回の判断がこの長さ終わらなければ
    stuck_cycle: dt.timedelta = dt.timedelta(minutes=10)
    #: 判断がこの長さできていなければ（市場が開いている間）
    no_ok_cycle: dt.timedelta = dt.timedelta(minutes=15)


def reason_to_restart(
    now: dt.datetime,
    *,
    started_at: dt.datetime,
    open_since: dt.datetime | None,
    last_tick: dt.datetime | None,
    cycle_started: dt.datetime | None,
    last_ok_cycle: dt.datetime | None,
    config: WatchdogConfig = WatchdogConfig(),
) -> str:
    """起動し直すべき理由。無ければ空。

    ``open_since`` は、市場が開いているならその開いた時刻（見回りが気づいた時刻）、閉まっているなら None。
    市場が開いた直後は、値段も判断もまだ無いので、開いた時刻から数える。
    """
    if now - started_at < config.grace:
        return ""
    if cycle_started is not None and now - cycle_started >= config.stuck_cycle:
        return f"判断の回が {_minutes(now - cycle_started)} 終わらない（{config.stuck_cycle.seconds // 60}分で起動し直す）"
    if open_since is None:
        return ""
    since = max(started_at, open_since)
    tick = max(last_tick, since) if last_tick else since
    if now - tick >= config.silent:
        return f"市場が開いているのに、値段が {_minutes(now - tick)} 届かない"
    ok = max(last_ok_cycle, since) if last_ok_cycle else since
    if cycle_started is None and now - ok >= config.no_ok_cycle:
        return f"市場が開いているのに、判断が {_minutes(now - ok)} できていない"
    return ""


def _minutes(delta: dt.timedelta) -> str:
    return f"{delta.total_seconds() / 60:.0f}分"
