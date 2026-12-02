"""FX の実際の約定の記録（追記のみ、1行1件の JSON）。``state/fx_live.jsonl``。

約定（execution）、建玉と資産の状態（snapshot）、読めなかったこと（error）を、起きた順に足す。
"""

from __future__ import annotations

import datetime as dt
import json
import os
from pathlib import Path
from typing import Any

DEFAULT_PATH = Path(os.environ.get("JQBT_FX_LIVE_LOG") or Path(__file__).resolve().parents[3] / "state" / "fx_live.jsonl")


def append(events: list[dict[str, Any]], path: Path = DEFAULT_PATH) -> None:
    if not events:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    now = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    with path.open("a", encoding="utf-8") as handle:
        for event in events:
            handle.write(json.dumps({"logged_at": now, **event}, ensure_ascii=False, default=str) + "\n")


def load(path: Path = DEFAULT_PATH) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


#: 見張り役とジョブが読む記録の長さ。これより古い判断（live_decision）と口座の状態（snapshot）は読まない
RECENT_DAYS = 3
#: 量が多い種類（全体のほとんど）。古いものは見張り役とジョブには要らない
_BULKY = ('"kind": "live_decision"', '"kind": "snapshot"', '"kind": "live_skip"')


def load_recent(path: Path = DEFAULT_PATH, days: int = RECENT_DAYS, now: dt.datetime | None = None) -> list[dict[str, Any]]:
    """見張り役とジョブ用の読み込み。古い判断と口座の状態を読み飛ばして、メモリを抑える。

    建玉の出入り・約定・エラーなどは全部残す。建てると決めた判断（建玉の決済の手法を知るのに要る）も、古くても残す。
    （2026-11-16〜25: 記録が 44MB になり、全部を1回の判断の中で何度も読んでいたため、見張り役がメモリ不足で25回落ちた）
    """
    if not path.exists():
        return []
    cutoff = ((now or dt.datetime.now(dt.timezone.utc)) - dt.timedelta(days=days)).astimezone(
        dt.timezone(dt.timedelta(hours=9))).isoformat(timespec="seconds")
    out = []
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            if not line.strip():
                continue
            head = line[:160]
            if any(k in head for k in _BULKY):
                at = head.split('"at": "', 1)[1][:25] if '"at": "' in head else ""
                opened = '"approved": true' in line and '"action": "open' in line
                if at < cutoff and not opened:
                    continue
            try:
                out.append(json.loads(line))
            except ValueError:  # 追記の途中の行（別のスレッドが書いている最中）。次の回に読む
                continue
    return out


def known_execution_ids(events: list[dict[str, Any]]) -> set[str]:
    return {str(e["executionId"]) for e in events if e.get("kind") == "execution" and "executionId" in e}
