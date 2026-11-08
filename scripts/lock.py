"""本番のイメージに入れるライブラリの版を固定する（requirements.lock を作り直す）。

    make lock

本番（Cloud Run と見張り役）は Linux（x86_64）・Python 3.12 なので、手元が Mac でも、その環境で入るものを解決する
（pip の ``--platform``。実際には何も入れない）。各ファイルのハッシュも書くので、イメージを作るときに
``--require-hashes`` で、ロックを作ったときと同じファイルだけが入る。

版を固定しないと、イメージを作るたびにその時点の最新が入り、テストした版と本番の版がずれる。
悪意のある新しい版が公開されたときに、注文用のキーを読めるコンテナへそのまま入る。
ライブラリを上げたいときは、これを動かして、差分を PR で見てから入れる。
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LOCK = ROOT / "requirements.lock"
EXTRAS = "gui,gcp,ai,watch,test"  # Dockerfile と CI が入れるもの
PLATFORMS = ("manylinux_2_28_x86_64", "manylinux_2_17_x86_64", "manylinux2014_x86_64", "linux_x86_64")


def resolve() -> list[dict]:
    with tempfile.TemporaryDirectory() as tmp:
        report = Path(tmp) / "report.json"
        cmd = [sys.executable, "-m", "pip", "install", "--quiet", "--dry-run", "--ignore-installed",
               "--report", str(report), "--python-version", "3.12", "--implementation", "cp",
               "--only-binary=:all:", "--target", str(Path(tmp) / "t"),
               *(a for p in PLATFORMS for a in ("--platform", p)), f".[{EXTRAS}]"]
        subprocess.run(cmd, cwd=ROOT, check=True)
        return json.loads(report.read_text())["install"]


def render(items: list[dict]) -> str:
    lines = ["# 自動で作るファイル。手で直さない（make lock。scripts/lock.py）",
             f"# Linux x86_64 / Python 3.12 向け。extras: {EXTRAS}", ""]
    for item in sorted(items, key=lambda i: i["metadata"]["name"].lower()):
        name, version = item["metadata"]["name"], item["metadata"]["version"]
        if name == "jqbt":  # このリポジトリ自身はイメージの中で -e で入れる
            continue
        hashes = item["download_info"].get("archive_info", {}).get("hashes", {})
        if "sha256" not in hashes:
            raise SystemExit(f"{name} のハッシュが取れない（{item['download_info'].get('url')}）")
        lines.append(f"{name.lower()}=={version} \\\n    --hash=sha256:{hashes['sha256']}")
    return "\n".join(lines) + "\n"


def main() -> None:
    LOCK.write_text(render(resolve()), encoding="utf-8")
    count = sum(1 for line in LOCK.read_text().splitlines() if "==" in line)
    print(f"{LOCK.name}: {count} 件")


if __name__ == "__main__":
    main()
