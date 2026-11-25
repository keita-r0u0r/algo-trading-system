"""健康診断（application/fx_health.py）: 動いているはずのものが、本当に動いているか。"""

from __future__ import annotations

import datetime as dt

from jqbt.application.fx_health import check_all, market_open, worst

JST = dt.timezone(dt.timedelta(hours=9))
NOW = dt.datetime(2026, 11, 3, 10, 0, tzinfo=JST)  # 火曜
M = dt.timedelta(minutes=1)
ACCOUNTS = ("ai", "carry_trend_USD_JPY")


def iso(t):
    return t.isoformat(timespec="seconds")


def healthy_watch():
    return {"trading": True, "version": "abc", "last_tick": iso(NOW - M), "last_ok_cycle": iso(NOW - 2 * M), "cycles": 5}


def decisions(ai_extra, rule_extra=None):
    return [{"kind": "live_decision", "at": iso(NOW - 3 * M), "account": "ai", "decision": {"action": "hold"}, **ai_extra},
            {"kind": "live_decision", "at": iso(NOW - 3 * M), "account": "carry_trend_USD_JPY",
             "decision": {"action": "hold"}, **(rule_extra if rule_extra is not None else {"logic": {"target": 1}})}]


def run(watch=None, events=None, **kw):
    base = dict(live_enabled=True, killed=False, paper_paused=False)
    base.update(kw)
    return check_all(NOW, watch=healthy_watch() if watch is None else watch,
                     live_events=decisions({"model": "gemini"}) if events is None else events, accounts=ACCOUNTS, **base)


def test_all_healthy():
    assert worst(run()) == "ok"


def test_ai_default_holds_are_caught():
    """AI を呼べないまま「持ち続ける」が並んでいる状態を、異常として出す（9時間気づかなかった件）。"""
    findings = run(events=decisions({"error": "JSONDecodeError: Expecting value"}))
    ai = next(f for f in findings if f.name == "ai")
    assert ai.state == "bad" and "JSONDecodeError" in ai.text
    assert findings[0].state == "bad"  # 悪いものが先頭


def test_watcher_problems():
    assert next(f for f in run(watch={}) if f.name == "見張り役").state == "bad"
    restarting = {**healthy_watch(), "last_tick": iso(NOW - 5 * M)}
    f = next(f for f in run(watch=restarting) if f.name == "見張り役")
    assert f.state == "warn" and "作り直し" in f.text and "待つだけ" in f.action and "09:55" in f.text
    down = {**healthy_watch(), "last_tick": iso(NOW - 30 * M)}
    f = next(f for f in run(watch=down) if f.name == "見張り役")
    assert f.state == "bad" and f.impact and f.action
    booting = {**healthy_watch(), "last_ok_cycle": None, "started_at": iso(NOW - 2 * M)}
    assert next(f for f in run(watch=booting) if f.name == "見張り役").state == "info"
    rejected = {**healthy_watch(), "last_ok_cycle": iso(NOW - 60 * M)}
    assert "口座に届いていない" in next(f for f in run(watch=rejected) if f.name == "見張り役").text


def test_switches_and_paper():
    assert next(f for f in run(killed=True) if f.name == "自動売買").state == "bad"
    paper = next(f for f in run(paper_paused=True) if f.name == "ペーパー運用")
    assert paper.state == "info"  # 実際の売買には関係ないので、知らせるだけ


def test_account_errors():
    events = decisions({"model": "gemini"}) + [{"kind": "live_ready", "at": iso(NOW - M), "ok": False, "note": "ERR-5012"}]
    assert any(f.name == "口座" and f.state == "bad" for f in run(events=events))


def test_market_closed_is_not_an_alarm():
    saturday = dt.datetime(2026, 11, 7, 12, 0, tzinfo=JST)
    assert not market_open(saturday) and market_open(NOW)
    assert not market_open(dt.datetime(2026, 11, 9, 6, 0, tzinfo=JST)) and market_open(dt.datetime(2026, 11, 9, 7, 0, tzinfo=JST))
    findings = check_all(saturday, watch={**healthy_watch(), "last_tick": iso(NOW)}, live_events=[], accounts=ACCOUNTS,
                         live_enabled=True, killed=False, paper_paused=False)
    assert worst(findings) == "info"


def test_calendar_stale_is_a_warning():
    from jqbt.application.fx_health import check_all

    now = dt.datetime(2026, 11, 4, 15, 0, tzinfo=JST)
    common = dict(watch={}, live_events=[], accounts=[], live_enabled=True, killed=False, paper_paused=False)
    old = check_all(now, **common, calendar={"fetched_at": "2026-11-04T10:00:00+09:00", "error": "x"})
    assert [f.state for f in old if f.name == "経済指標の予定"] == ["warn"]
    fresh = check_all(now, **common, calendar={"fetched_at": "2026-11-04T14:30:00+09:00"})
    assert [f.state for f in fresh if f.name == "経済指標の予定"] == ["ok"]
    assert not [f for f in check_all(now, **common) if f.name == "経済指標の予定"]


def test_ai_gap_right_after_restart_is_only_a_warning():
    from jqbt.application.fx_health import decider_health

    now = dt.datetime(2026, 11, 3, 22, 20, tzinfo=JST)
    events = [{"kind": "live_decision", "account": "ai", "model": "m", "at": "2026-11-03T21:56:00+09:00"},
              {"kind": "live_decision", "account": "ai", "note": "呼ばなかった", "at": "2026-11-03T22:06:00+09:00"}]
    assert decider_health(events, "ai", now)["state"] == "bad"
    h = decider_health(events, "ai", now, restarted_at=dt.datetime(2026, 11, 3, 22, 18, tzinfo=JST))
    assert h["state"] == "warn" and "反映" in h["text"]
    late = decider_health(events, "ai", now, restarted_at=dt.datetime(2026, 11, 3, 22, 0, tzinfo=JST))
    assert late["state"] == "bad"  # 起動から10分を超えても戻らなければ異常


def test_positions_of_unknown_deciders_are_flagged():
    import datetime as dt

    from jqbt.application.fx_health import check_all

    jst = dt.timezone(dt.timedelta(hours=9))
    events = [{"kind": "live_open", "account": "jev", "symbol": "USD_JPY", "side": "BUY", "size": 300,
               "position_id": 5, "at": "2026-11-04T09:00:00+09:00"}]
    findings = check_all(dt.datetime(2026, 11, 4, 10, tzinfo=jst), watch={}, live_events=events, accounts=["ai"],
                         live_enabled=True, killed=False, paper_paused=False)
    [f] = [f for f in findings if f.name == "管理していない建玉"]
    assert f.state == "bad" and "jev" in f.text
    findings = check_all(dt.datetime(2026, 11, 4, 10, tzinfo=jst), watch={}, live_events=events, accounts=["ai", "jev"],
                         live_enabled=True, killed=False, paper_paused=False)
    assert not [f for f in findings if f.name == "管理していない建玉"]


def test_market_status_decides_when_known_and_time_otherwise():
    from jqbt.application.fx_health import market_is_open

    saturday = dt.datetime(2026, 11, 7, 15, 0, tzinfo=JST)
    assert not market_is_open(saturday)
    assert not market_is_open(NOW, "CLOSE") and not market_is_open(NOW, "MAINTENANCE")
    assert market_is_open(saturday, "OPEN") and market_is_open(NOW)


def test_closed_market_status_silences_stopped_deciders():
    stale = [{"kind": "live_decision", "account": "ai", "at": "2026-11-02T05:56:00+09:00", "decision": {"action": "hold"}}]
    closed = check_all(NOW, watch={}, live_events=stale, accounts=["ai"], live_enabled=True, killed=False,
                       paper_paused=False, market_status="CLOSE")
    assert [f.state for f in closed if f.name == "ai"] == ["info"]


def test_not_live_decider_has_no_decision_row():
    findings = check_all(NOW, watch=healthy_watch(), live_events=[], accounts=ACCOUNTS, live_enabled=True,
                         killed=False, paper_paused=False, not_live=list(ACCOUNTS))
    assert not any(f.name in ACCOUNTS for f in findings)


def test_self_restarts_are_reported():
    """見回りが自分で起動し直したら知らせる。何度も続けば注意。"""
    import datetime as _dt

    from jqbt.application.fx_health import check_all

    jst = _dt.timezone(_dt.timedelta(hours=9))
    now = _dt.datetime(2026, 11, 10, 12, 0, tzinfo=jst)
    fresh = (now - _dt.timedelta(seconds=10)).isoformat()
    watch = {"last_tick": fresh, "last_ok_cycle": fresh, "started_at": (now - _dt.timedelta(hours=1)).isoformat(),
             "trading": True, "version": "x",
             "restarts": [{"at": (now - _dt.timedelta(hours=30)).isoformat(), "reason": "古い"},
                          {"at": (now - _dt.timedelta(hours=1)).isoformat(), "reason": "値段が 4分 届かない"}]}

    def find(w):
        return [f for f in check_all(now, watch=w, live_events=[], accounts=[], live_enabled=True, killed=False,
                                     paper_paused=True) if f.name == "見張り役の見回り"]

    one = find(watch)
    assert len(one) == 1 and one[0].state == "info" and "1回" in one[0].text and "4分" in one[0].text
    many = {**watch, "restarts": [{"at": (now - _dt.timedelta(hours=h)).isoformat(), "reason": "r"} for h in (1, 2, 3)]}
    assert find(many)[0].state == "warn"
    assert find({**watch, "restarts": []}) == []


# --- GMO が注文を受け付けているか（2026-11-17〜18 の未同意の規約） --------------------------------
def _orders_now():
    import datetime as _dt
    return _dt.datetime(2026, 11, 18, 11, 0, tzinfo=_dt.timezone(_dt.timedelta(hours=9)))


def _err(minutes_ago, text):
    import datetime as _dt
    return {"kind": "live_error", "at": (_orders_now() - _dt.timedelta(minutes=minutes_ago)).isoformat(), "account": "jev",
            "error": text}


def test_unsigned_agreement_is_reported_as_blocking():
    from jqbt.application.fx_health import order_findings

    events = [_err(m, "ERR-5014: One or more agreements are unsigned.") for m in (20, 15, 10, 5)]
    [f] = order_findings(events, _orders_now())
    assert f.state == "bad" and "未同意の規約" in f.text and "ERR-5014" in f.text
    assert "同意する" in f.action and "閉じることもできない" in f.impact


def test_repeated_unknown_errors_are_bad_and_a_single_one_is_a_warning():
    from jqbt.application.fx_health import order_findings

    [one] = order_findings([_err(5, "ERR-9999: something")], _orders_now())
    assert one.state == "warn"
    [many] = order_findings([_err(m, "ERR-9999: something") for m in (15, 10, 5)], _orders_now())
    assert many.state == "bad" and "続いている" in many.text


def test_close_decision_that_does_not_go_through_is_reported():
    import datetime as _dt

    from jqbt.application.fx_health import order_findings

    now = _orders_now()
    at = lambda m: (now - _dt.timedelta(minutes=m)).isoformat()  # noqa: E731
    opened = [{"kind": "live_open", "at": at(600), "account": "jev", "symbol": "EUR_JPY", "side": "SELL", "size": 316,
               "position_id": 1, "price": 176.423},
              {"kind": "live_protect", "at": at(600), "account": "jev", "position_id": 1, "stop": 176.594, "take": None}]
    close = lambda m: {"kind": "live_decision", "at": at(m), "account": "jev", "approved": True,  # noqa: E731
                       "decision": {"action": "close"}}
    stuck = order_findings(opened + [close(30), close(25), close(5)], now)
    assert len(stuck) == 1 and stuck[0].state == "bad" and "30分残っている" in stuck[0].text
    assert order_findings(opened + [close(5)], now) == []  # 判断してすぐは待つ
    done = opened + [close(30), {"kind": "live_close", "at": at(28), "account": "jev", "position_id": 1}]
    assert order_findings(done, now) == []


def test_errors_before_a_successful_order_are_resolved():
    import datetime as _dt

    from jqbt.application.fx_health import order_findings

    now = _orders_now()
    events = [_err(m, "ERR-5014: One or more agreements are unsigned.") for m in (30, 20)]
    events.append({"kind": "live_close", "at": (now - _dt.timedelta(minutes=10)).isoformat(), "account": "jev",
                   "position_id": 1})
    [f] = order_findings(events, now)
    assert f.state == "info" and "注文は通った" in f.text


def test_many_restarts_in_a_day_are_bad():
    import datetime as _dt

    from jqbt.application.fx_health import check_all

    jst = _dt.timezone(_dt.timedelta(hours=9))
    now = _dt.datetime(2026, 11, 25, 23, 40, tzinfo=jst)
    fresh = (now - _dt.timedelta(seconds=10)).isoformat()
    watch = {"last_tick": fresh, "last_ok_cycle": fresh, "started_at": (now - _dt.timedelta(minutes=5)).isoformat(),
             "trading": True, "version": "x",
             "restarts": [{"at": (now - _dt.timedelta(hours=h)).isoformat(), "reason": "予期せず止まり"} for h in range(6)]}
    [f] = [f for f in check_all(now, watch=watch, live_events=[], accounts=[], live_enabled=True, killed=False,
                                paper_paused=True) if f.name == "見張り役の見回り"]
    assert f.state == "bad" and "6回" in f.text
