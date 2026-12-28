from __future__ import annotations

import json
import os
import re
import secrets
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from . import config


_ID_RE = re.compile(r"^[A-Za-z0-9_-]{4,80}$")
_UNSAFE_NAME_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def new_session_id() -> str:
    return time.strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(2)


def valid_session_id(session_id: str) -> bool:
    return bool(_ID_RE.match(session_id or ""))


def session_path(session_id: str) -> Path:
    if not valid_session_id(session_id):
        raise ValueError("invalid session id")
    return config.SESSION_DIR / session_id / "session.json"


def save_snapshot(snapshot: dict[str, Any]) -> None:
    session_id = snapshot["id"]
    path = session_path(session_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    text = json.dumps(snapshot, ensure_ascii=False, indent=2)
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def load_snapshot(session_id: str) -> dict[str, Any] | None:
    if not valid_session_id(session_id):
        return None
    path = session_path(session_id)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None
    if not isinstance(data, dict) or data.get("id") != session_id:
        return None
    return data


def summary_of(snapshot: dict[str, Any]) -> dict[str, Any]:
    notes = snapshot.get("notes") or {}
    return {
        "id": snapshot.get("id"),
        "title": snapshot.get("title") or "未命名课程",
        "status": snapshot.get("status") or "unknown",
        "source": snapshot.get("source"),
        "source_label": snapshot.get("source_label") or "",
        "created_at": snapshot.get("created_at") or "",
        "created_ts": snapshot.get("created_ts") or 0,
        "audio_seconds": snapshot.get("audio_seconds") or 0,
        "segment_count": len(snapshot.get("segments") or []),
        "section_count": len(notes.get("sections") or []),
        "summary": notes.get("summary") or "",
        "error": snapshot.get("error") or "",
    }


def list_session_summaries(limit: int = 30) -> list[dict[str, Any]]:
    if not config.SESSION_DIR.exists():
        return []
    items: list[dict[str, Any]] = []
    for p in config.SESSION_DIR.glob("*/session.json"):
        try:
            snap = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(snap, dict) and snap.get("id"):
                items.append(summary_of(snap))
        except Exception:
            continue
    items.sort(key=lambda s: s.get("created_ts") or 0, reverse=True)
    return items[:limit]


def safe_filename(name: str, fallback: str = "upload") -> str:
    base = Path(name or "").name
    base = _UNSAFE_NAME_RE.sub("_", base).strip(" .")
    return base[:120] or fallback


def make_upload_path(upload_name: str) -> tuple[Path, str]:
    config.ensure_dirs()
    safe = safe_filename(upload_name)
    suffix = Path(safe).suffix.lower()
    if len(suffix) > 10 or not re.fullmatch(r"\.[a-z0-9]+", suffix or ""):
        suffix = ""
    stored = f"{secrets.token_hex(6)}{suffix}"
    return config.UPLOAD_DIR / stored, safe

