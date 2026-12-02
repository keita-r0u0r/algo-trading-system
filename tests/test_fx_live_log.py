"""見張り役とジョブ用の読み込み: 古い判断と口座の状態を読み飛ばし、建玉の出入りと建てた判断は残す。"""

from __future__ import annotations

import datetime as dt
import json

from jqbt.infrastructure import fx_live_log

JST = dt.timezone(dt.timedelta(hours=9))
NOW = dt.datetime(2026, 11, 26, 0, 0, tzinfo=JST)


def _write(path, rows):
    path.write_text("".join(json.dumps({"logged_at": "x", **r}, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")


def test_old_bulky_events_are_skipped_but_trading_records_are_kept(tmp_path):
    old, new = "2026-11-10T10:00:00+09:00", "2026-11-25T10:00:00+09:00"
    rows = [{"kind": "live_decision", "at": old, "account": "jev", "approved": False, "decision": {"action": "hold"}},
            {"kind": "snapshot", "at": old, "assets": {}},
            {"kind": "live_decision", "at": old, "account": "carry", "approved": True, "decision": {"action": "open_long"}},
            {"kind": "live_open", "at": old, "account": "carry", "position_id": 1},
            {"kind": "execution", "at": old, "executionId": 9, "settleType": "OPEN"},
            {"kind": "live_decision", "at": new, "account": "jev", "approved": False, "decision": {"action": "hold"}},
            {"kind": "snapshot", "at": new, "assets": {}}]
    path = tmp_path / "fx_live.jsonl"
    _write(path, rows)
    kept = fx_live_log.load_recent(path, now=NOW)
    kinds = [(e["kind"], e["at"][:10], (e.get("decision") or {}).get("action")) for e in kept]
    assert ("live_decision", "2026-11-10", "hold") not in kinds  # 古い様子見は読まない
    assert ("snapshot", "2026-11-10", None) not in kinds
    assert ("live_decision", "2026-11-10", "open_long") in kinds  # 建てた判断は古くても残す
    assert ("live_open", "2026-11-10", None) in kinds and ("execution", "2026-11-10", None) in kinds
    assert ("live_decision", "2026-11-25", "hold") in kinds and ("snapshot", "2026-11-25", None) in kinds
    assert len(fx_live_log.load(path)) == len(rows)  # 画面用の読み込みは全部


def test_a_half_written_last_line_is_skipped(tmp_path):
    """別のスレッドが追記している最中に読んでも、止まらない。"""
    path = tmp_path / "fx_live.jsonl"
    path.write_text(json.dumps({"kind": "live_open", "at": "2026-11-25T10:00:00+09:00", "position_id": 1}) + "\n"
                    + '{"kind": "live_decision", "at": "2026-11-25T10:05', encoding="utf-8")
    assert [e["kind"] for e in fx_live_log.load_recent(path, now=NOW)] == ["live_open"]
