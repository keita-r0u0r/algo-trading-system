"""CHANGELOG.md の見出しが崩れていないこと（リリースログは見出しから PR を拾う: scripts/fx_verify.py）。"""

from __future__ import annotations

import re
from pathlib import Path

TEXT = (Path(__file__).resolve().parents[1] / "CHANGELOG.md").read_text(encoding="utf-8")


def test_entries_are_headings_on_their_own_lines():
    """PR の項目が、見出し以外の行の途中に入り込んでいない。"""
    stray = [line for line in TEXT.splitlines() if re.search(r"## #\d+ ·", line) and not line.startswith("## #")]
    assert not stray, stray


def test_pr_numbers_are_unique_and_newest_first():
    numbers = [int(n) for n in re.findall(r"^## #(\d+) ·", TEXT, re.M)]
    assert numbers and numbers == sorted(set(numbers), reverse=True)
