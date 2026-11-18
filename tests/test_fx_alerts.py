"""異常のメール: いつ・何を知らせるか。"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass

from jqbt.application.fx_alerts import MARKER, alerts_to_send, log_line

JST = dt.timezone(dt.timedelta(hours=9))
T0 = dt.datetime(2026, 11, 18, 10, 0, tzinfo=JST)
M = dt.timedelta(minutes=1)


@dataclass(frozen=True)
class F:
    name: str
    state: str
    text: str = "注文がはじかれている"
    impact: str = "閉じられない"
    action: str = "GMO で同意する"


def test_new_bad_finding_is_sent_once_then_repeated_hourly():
    findings = [F("GMOへの注文", "bad"), F("見張り役", "ok")]
    alerts, sent = alerts_to_send(findings, {}, T0)
    assert [(a.key, a.kind) for a in alerts] == [("GMOへの注文", "異常")]
    assert "GMO で同意する" in alerts[0].text
    again, sent2 = alerts_to_send(findings, sent, T0 + 30 * M)
    assert again == [] and sent2 == sent  # 30分後はくり返さない
    later, _ = alerts_to_send(findings, sent, T0 + 61 * M)
    assert [a.kind for a in later] == ["異常"]


def test_resolved_is_sent_once():
    _, sent = alerts_to_send([F("GMOへの注文", "bad")], {}, T0)
    alerts, sent2 = alerts_to_send([F("GMOへの注文", "info")], sent, T0 + 10 * M)
    assert [(a.key, a.kind) for a in alerts] == [("GMOへの注文", "直った")]
    assert sent2 == {}
    assert alerts_to_send([F("GMOへの注文", "info")], sent2, T0 + 20 * M)[0] == []


def test_warnings_are_not_mailed_and_kill_switch_is_not_repeated():
    assert alerts_to_send([F("口座", "warn")], {}, T0)[0] == []
    _, sent = alerts_to_send([F("自動売買", "bad", "キルスイッチが入っている")], {}, T0)
    assert alerts_to_send([F("自動売買", "bad", "キルスイッチが入っている")], sent, T0 + 300 * M)[0] == []


def test_log_line_carries_the_marker():
    [a], _ = alerts_to_send([F("GMOへの注文", "bad")], {}, T0)
    line = log_line(a)
    assert line.startswith(MARKER + " [異常] GMOへの注文: ")


def test_alerts_of_one_check_go_out_as_one_line():
    from jqbt.application.fx_alerts import log_lines

    alerts, _ = alerts_to_send([F("GMOへの注文", "bad"), F("閉じる判断（jev）", "bad")], {}, T0)
    [line] = log_lines(alerts)
    assert line.startswith(MARKER) and "GMOへの注文" in line and "閉じる判断（jev）" in line
    assert log_lines([]) == []
