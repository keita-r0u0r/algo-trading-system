"""画面に HTML で出す値が、タグとして動かないこと。"""

from __future__ import annotations

import re
from pathlib import Path

from jqbt.interfaces.gui.markup import esc, pill

APP = Path(__file__).resolve().parents[1] / "src" / "jqbt" / "interfaces" / "gui" / "app.py"
PAYLOAD = "<iframe srcdoc=\"<script>parent.x=1</script>\"></iframe>"


def test_esc_neutralizes_tags():
    out = esc(PAYLOAD)
    assert "<" not in out and ">" not in out and '"' not in out


def test_pill_escapes_text_and_kind():
    out = pill(PAYLOAD, "ok\" onclick=\"x")
    assert "<iframe" not in out
    assert out.startswith('<span class="pill ok&quot; onclick=&quot;x">')


def test_pill_keeps_plain_text():
    assert pill("見張り: 動いている（07:01）", "ok") == '<span class="pill ok">見張り: 動いている（07:01）</span>'


def test_app_has_no_local_pill_that_skips_escaping():
    """app.py が markup の pill を使っていること（escape しない古い定義が戻っていない）。"""
    src = APP.read_text(encoding="utf-8")
    assert not re.search(r"^def pill\(", src, re.M)
    assert "from jqbt.interfaces.gui.markup import" in src
