"""画面に HTML として出す部品。値はかならずエスケープしてから埋める。

記録の中身（AI の理由・API のエラー・外部の経済指標の題名など）は、外から来た文字列。Streamlit の
``unsafe_allow_html`` は ``<script>`` は止めるが、``<iframe srcdoc>`` の中のスクリプトは画面と同じ権限で動く
（Streamlit 1.66 で確かめた）。そのまま埋めると、画面のボタン（キルスイッチなど）を勝手に押されうる。
"""

from __future__ import annotations

import html
from typing import Any


def esc(value: Any) -> str:
    """HTML に埋める値。"""
    return html.escape(str(value))


def pill(text: Any, kind: str = "info") -> str:
    """状態の札。中身はエスケープする。"""
    return f'<span class="pill {esc(kind)}">{esc(text)}</span>'
