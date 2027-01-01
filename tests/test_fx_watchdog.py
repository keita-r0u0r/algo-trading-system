"""見張り役の見回り: いつ起動し直すか。"""

from __future__ import annotations

import datetime as dt

from jqbt.application.fx_watchdog import WatchdogConfig, reason_to_restart

JST = dt.timezone(dt.timedelta(hours=9))
START = dt.datetime(2026, 11, 10, 7, 0, tzinfo=JST)  # 火曜（市場は開いている）
M = dt.timedelta(minutes=1)


def check(now, *, open_since=START, last_tick=None, cycle_started=None, last_ok_cycle=None, started_at=START):
    return reason_to_restart(now, started_at=started_at, open_since=open_since, last_tick=last_tick,
                             cycle_started=cycle_started, last_ok_cycle=last_ok_cycle)


def test_healthy_watcher_is_left_alone():
    now = START + 60 * M
    assert check(now, last_tick=now - 5 * dt.timedelta(seconds=1), last_ok_cycle=now - 4 * M) == ""


def test_nothing_happens_during_grace_after_start():
    """起動してすぐは値段も判断も無い。10分は待つ（起動し直しを繰り返さない）。"""
    assert check(START + 9 * M) == ""


def test_silent_feed_while_market_is_open():
    """2026-11-08: 配信が黙って途切れ、値段が来ないまま待ち続けた。"""
    now = START + 60 * M
    reason = check(now, last_tick=now - 4 * M, last_ok_cycle=now - 4 * M)
    assert "値段" in reason and "4分" in reason


def test_silence_is_normal_while_market_is_closed():
    now = START + 60 * M
    assert check(now, open_since=None, last_tick=now - 600 * M, last_ok_cycle=now - 600 * M) == ""


def test_market_just_opened_counts_from_the_open():
    """月曜 7:00。最後の値段と判断は土曜だが、開いてからまだ数分なら待つ。"""
    started = START - 3 * 24 * 60 * M
    opened = START
    saturday = started + 10 * M
    assert reason_to_restart(opened + 2 * M, started_at=started, open_since=opened, last_tick=saturday,
                             cycle_started=None, last_ok_cycle=saturday) == ""
    assert "値段" in reason_to_restart(opened + 4 * M, started_at=started, open_since=opened, last_tick=saturday,
                                       cycle_started=None, last_ok_cycle=saturday)


def test_stuck_cycle_restarts_even_when_market_is_closed():
    """GMOコインや AI への問い合わせが返ってこず、判断の回が終わらない。"""
    now = START + 60 * M
    reason = check(now, open_since=None, cycle_started=now - 11 * M)
    assert "終わらない" in reason


def test_cycle_running_but_not_yet_stuck_is_fine():
    now = START + 60 * M
    assert check(now, last_tick=now, cycle_started=now - 9 * M, last_ok_cycle=now - 20 * M) == ""


def test_no_successful_cycle_for_too_long():
    """値段は届いているのに、判断が毎回失敗する・始まらない。"""
    now = START + 60 * M
    reason = check(now, last_tick=now, last_ok_cycle=now - 16 * M)
    assert "判断" in reason and "16分" in reason


def test_limits_can_be_changed():
    config = WatchdogConfig(grace=dt.timedelta(0), silent=dt.timedelta(seconds=5))
    now = START + dt.timedelta(seconds=6)
    assert reason_to_restart(now, started_at=START, open_since=START, last_tick=None, cycle_started=None,
                             last_ok_cycle=None, config=config)


def test_unexpected_exit_is_told_apart_from_deploys_and_watchdog_restarts():
    from jqbt.application.fx_watchdog import unexpected_exit

    now = START + 60 * M
    alive = {"version": "v1", "started_at": (START).isoformat(), "last_tick": (now - 2 * M).isoformat(), "restarts": []}
    note = unexpected_exit(alive, "v1", now)
    assert note and "予期せず" in note["reason"]
    assert unexpected_exit({**alive, "version": "v0"}, "v1", now) is None  # 反映で入れ替わった
    assert unexpected_exit({**alive, "last_tick": (now - 120 * M).isoformat()}, "v1", now) is None  # 前から止まっていた
    watchdog = {**alive, "restarts": [{"at": (START + 50 * M).isoformat(), "reason": "値段が届かない"}]}
    assert unexpected_exit(watchdog, "v1", now) is None  # 見回りが止めた（記録済み）
    assert unexpected_exit({}, "v1", now) is None


def test_market_status_asks_gmo_every_few_minutes_and_falls_back_to_none():
    import datetime as dt

    from jqbt.application.fx_watchdog import MarketStatus

    answers = iter(["CLOSE", RuntimeError("down")])
    calls = []

    def fetch():
        calls.append(1)
        a = next(answers)
        if isinstance(a, Exception):
            raise a
        return a

    t0 = dt.datetime(2027, 1, 1, 12, 0, tzinfo=dt.timezone.utc)
    m = MarketStatus(fetch)
    assert m.get(t0) == "CLOSE"
    assert m.get(t0 + dt.timedelta(minutes=4)) == "CLOSE"  # 覚えている間は聞き直さない
    assert len(calls) == 1
    assert m.get(t0 + dt.timedelta(minutes=5)) is None  # 聞けなければ時刻で判定させる
    assert len(calls) == 2


def test_holiday_close_is_not_a_reason_to_restart():
    """元日（金曜）でも GMO が CLOSE なら、値段が来なくても起動し直さない。"""
    import datetime as dt

    from jqbt.application.fx_health import JST, market_is_open
    from jqbt.application.fx_watchdog import reason_to_restart

    now = dt.datetime(2027, 1, 1, 22, 0, tzinfo=JST)
    assert not market_is_open(now, "CLOSE")
    open_since = now if market_is_open(now, "CLOSE") else None
    assert reason_to_restart(now, started_at=now - dt.timedelta(hours=10), open_since=open_since,
                             last_tick=now - dt.timedelta(hours=10), cycle_started=None,
                             last_ok_cycle=now - dt.timedelta(hours=10)) == ""


def test_restarts_are_not_carried_over_a_new_version():
    from jqbt.application.fx_watchdog import carried_restarts

    previous = {"version": "old", "restarts": [{"at": "2027-01-01T05:52:00+09:00", "reason": "x"}]}
    assert carried_restarts(previous, "new") == []
    assert carried_restarts(previous, "old") == previous["restarts"]
