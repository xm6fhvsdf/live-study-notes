#!/usr/bin/env python3
"""End-to-end check against a running 随堂记 server (no browser required).

Example:
  set STUDY_API_TOKEN=...
  python scripts/e2e_demo.py --speed 2.0

It streams the bundled demo WAV through /api/sessions/file at the given speed,
waits for live transcription -> notes -> finalization, then downloads both
exports to artifacts/exports/.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def opener():
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default=os.environ.get("STUDY_BASE_URL", "http://127.0.0.1:8765"))
    parser.add_argument("--token", default=os.environ.get("STUDY_API_TOKEN", ""))
    parser.add_argument("--speed", type=float, default=2.0)
    parser.add_argument("--audio", default=str(ROOT / "data" / "demo" / "demo.wav"))
    parser.add_argument("--timeout", type=float, default=240)
    args = parser.parse_args()
    if not args.token:
        print("Set STUDY_API_TOKEN or pass --token", file=sys.stderr)
        return 2
    base = args.base.rstrip("/")
    hdr = {"X-App-Token": args.token}
    op = opener()

    def get_json(path: str):
        with op.open(urllib.request.Request(base + path, headers=hdr), timeout=20) as r:
            return json.loads(r.read().decode("utf-8"))

    def post_json(path: str, body: dict):
        raw = json.dumps(body).encode("utf-8")
        req = urllib.request.Request(
            base + path,
            data=raw,
            headers={**hdr, "Content-Type": "application/json"},
            method="POST",
        )
        with op.open(req, timeout=30) as r:
            return json.loads(r.read().decode("utf-8"))

    meta = get_json("/api/meta")
    print("META", {
        "asr": meta["asr"]["status"],
        "llm": meta["llm"]["status"],
        "devices": len(meta["audio"]["devices"]),
        "gpu": meta["hardware"].get("gpu"),
    })
    if meta["asr"]["status"] != "ready" or meta["llm"]["status"] != "ready":
        print("Models are not ready yet", file=sys.stderr)
        return 3
    if meta.get("active_session_id"):
        print("Another session is active:", meta["active_session_id"], file=sys.stderr)
        return 4

    audio_path = Path(args.audio)
    audio = audio_path.read_bytes()
    params = urllib.parse.urlencode(
        {
            "name": audio_path.name,
            "title": "示例课：梯度下降与学习率",
            "language": "zh",
            "hint": "梯度下降、损失函数、学习率、步长、凸函数、局部最小值",
            "speed": args.speed,
        }
    )
    req = urllib.request.Request(
        f"{base}/api/sessions/file?{params}",
        data=audio,
        headers={**hdr, "Content-Type": "application/octet-stream"},
        method="POST",
    )
    t0 = time.monotonic()
    with op.open(req, timeout=120) as r:
        snap = json.loads(r.read().decode("utf-8"))
    sid = snap["id"]
    print(f"START {sid} speed={args.speed} status={snap['status']}", flush=True)

    last = None
    started = time.monotonic()
    while time.monotonic() - started < args.timeout:
        snap = get_json(f"/api/sessions/{sid}")
        notes = snap.get("notes") or {}
        sig = (
            snap["status"],
            len(snap.get("segments") or []),
            len(notes.get("sections") or []),
            len(notes.get("terms") or []),
            len(notes.get("questions") or []),
            notes.get("updates"),
        )
        if sig != last:
            print(
                f"{time.monotonic() - t0:5.1f}s {snap['status']:<10} "
                f"audio={snap.get('audio_seconds', 0):5.1f}s seg={sig[1]:>2} "
                f"sections={sig[2]:>2} terms={sig[3]:>2} quiz={sig[4]:>2} "
                f"note_updates={sig[5]}",
                flush=True,
            )
            last = sig
        if snap["status"] in ("done", "error", "interrupted"):
            break
        if snap.get("interim") and not getattr(main, "_saw_interim", False):
            main._saw_interim = True
            print("  interim:", snap["interim"].get("text", "")[:80], flush=True)
        time.sleep(0.6)
    else:
        print("E2E TIMEOUT", file=sys.stderr)
        return 5

    notes = snap.get("notes") or {}
    print("FINAL STATUS", snap["status"], "error=", snap.get("error"), "warning=", snap.get("warning"))
    print("TITLE", snap.get("title"))
    print("SUMMARY", notes.get("summary"))
    print("SECTIONS")
    for i, sec in enumerate(notes.get("sections") or [], 1):
        print(f"  {i:02d}. [{sec.get('start')}–{sec.get('end')}] {sec.get('heading')}")
        for p in sec.get("points") or []:
            print("      -", p)
    print("TERMS", [(t.get("term"), t.get("definition")) for t in notes.get("terms") or []][:10])
    print("QUESTIONS", [(q.get("question"), q.get("answer")) for q in notes.get("questions") or []][:6])
    print("TRANSCRIPT")
    for seg in snap.get("segments") or []:
        print(f"  [{seg.get('start')}–{seg.get('end')}] {seg.get('text')}")

    out_dir = ROOT / "artifacts" / "exports"
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "e2e-session.json").write_text(
        json.dumps(snap, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    for fmt in ("md", "html"):
        with op.open(
            urllib.request.Request(
                f"{base}/api/sessions/{sid}/export?format={fmt}", headers=hdr
            ),
            timeout=30,
        ) as r:
            content = r.read()
        path = out_dir / f"demo-study-notes.{fmt}"
        path.write_bytes(content)
        print("EXPORT", path.relative_to(ROOT), len(content), "bytes")

    ok = snap["status"] == "done" and bool(notes.get("sections")) and bool(snap.get("segments"))
    return 0 if ok else 6


if __name__ == "__main__":
    raise SystemExit(main())
