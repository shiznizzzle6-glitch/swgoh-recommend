"""Remember which Rise of the Empire missions you've beaten, and how readiness grows.

The game API doesn't say which missions *you* cleared, so wins are ticked by hand
on the page. Readiness is computed from your roster, so it is snapshotted
automatically whenever it changes.

Both live in the data dir, which the Docker volume keeps across rebuilds.
"""
from __future__ import annotations

import json
import os
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

WINS_FILE = "rote_wins.json"
PROGRESS_FILE = "rote_progress.jsonl"

_LOCK = threading.Lock()


@dataclass
class RoteSnapshot:
    ts: float
    ready: dict[int, int]  # phase -> missions you can field a proven team for
    effort: dict[int, int] = field(default_factory=dict)  # phase -> effort left

    @property
    def day(self) -> str:
        return datetime.fromtimestamp(self.ts, tz=timezone.utc).strftime("%Y-%m-%d")


def _read_wins(path: Path) -> dict[str, dict[str, str]]:
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def load_wins(data_dir: str | Path, ally_code: str) -> dict[str, str]:
    """Mission id -> ISO date you first marked it won."""
    try:
        return dict(_read_wins(Path(data_dir) / WINS_FILE).get(str(ally_code), {}))
    except (OSError, ValueError):
        return {}


def set_win(data_dir: str | Path, ally_code: str, mission_id: str, won: bool) -> dict[str, str]:
    """Tick or untick a mission. Raises if it can't be saved, so the page can say so.

    An unreadable wins file also raises rather than being overwritten: it is
    hand-entered history that can't be regenerated.
    """
    path = Path(data_dir) / WINS_FILE
    with _LOCK:
        everyone = _read_wins(path)
        mine = everyone.setdefault(str(ally_code), {})
        if won:
            mine.setdefault(mission_id, datetime.now(timezone.utc).strftime("%Y-%m-%d"))
        else:
            mine.pop(mission_id, None)
        path.parent.mkdir(parents=True, exist_ok=True)
        # Write-then-rename so a crash mid-write can't leave half a file.
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(everyone, indent=1, sort_keys=True), encoding="utf-8")
        os.replace(tmp, path)
    return dict(mine)


def load_progress(data_dir: str | Path, ally_code: str) -> list[RoteSnapshot]:
    path = Path(data_dir) / PROGRESS_FILE
    out: list[RoteSnapshot] = []
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return out
    for line in lines:
        try:
            row = json.loads(line)
            if str(row["ally_code"]) != str(ally_code):
                continue
            out.append(
                RoteSnapshot(
                    ts=float(row["ts"]),
                    ready={int(k): v for k, v in row["ready"].items()},
                    effort={int(k): v for k, v in row.get("effort", {}).items()},
                )
            )
        except (ValueError, KeyError, TypeError, AttributeError):
            continue
    out.sort(key=lambda s: s.ts)
    return out


def record_progress(
    data_dir: str | Path,
    ally_code: str,
    ready: dict[int, int],
    effort: dict[int, int],
    now: float | None = None,
) -> bool:
    """Append a readiness snapshot when it says something new. Never raises on I/O."""
    snap = RoteSnapshot(time.time() if now is None else now, ready, effort)
    with _LOCK:
        history = load_progress(data_dir, ally_code)
        if history:
            last = history[-1]
            if last.ready == ready and last.effort == effort:
                return False
        row = {"ts": round(snap.ts, 3), "ally_code": str(ally_code), "ready": ready, "effort": effort}
        path = Path(data_dir) / PROGRESS_FILE
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(row) + "\n")
            return True
        except OSError:
            return False
