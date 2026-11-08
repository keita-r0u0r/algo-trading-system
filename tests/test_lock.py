"""requirements.lock が、pyproject.toml の依存をすべて含み、ハッシュつきで固定されていること。"""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EXTRAS = ("gui", "gcp", "ai", "watch", "test")  # scripts/lock.py と同じ


def _name(requirement: str) -> str:
    return re.split(r"[\[<>=!~ ;]", requirement, maxsplit=1)[0].lower().replace("_", "-")


def _locked() -> dict[str, str]:
    text = (ROOT / "requirements.lock").read_text(encoding="utf-8")
    return {m[1].replace("_", "-"): m[2] for m in re.finditer(r"^([a-z0-9._-]+)==(\S+)", text, re.M)}


def test_every_declared_dependency_is_locked():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    wanted = list(project["dependencies"])
    for extra in EXTRAS:
        wanted += project["optional-dependencies"][extra]
    missing = sorted({_name(r) for r in wanted} - set(_locked()))
    assert not missing, f"requirements.lock に無い: {missing}（make lock で作り直す）"


def test_every_line_has_a_hash():
    text = (ROOT / "requirements.lock").read_text(encoding="utf-8")
    pins = re.findall(r"^[a-z0-9._-]+==\S+ \\\n    --hash=sha256:[0-9a-f]{64}$", text, re.M)
    assert len(pins) == len(_locked()) > 0


def test_dev_only_tools_are_not_in_the_image():
    locked = _locked()
    assert not {"jupyter", "notebook", "matplotlib", "duckdb"} & set(locked)


def test_lock_extras_match_the_script():
    script = (ROOT / "scripts" / "lock.py").read_text(encoding="utf-8")
    assert f'EXTRAS = "{",".join(EXTRAS)}"' in script
