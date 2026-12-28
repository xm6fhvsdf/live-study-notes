from __future__ import annotations

import logging
import math
import os
import threading
import time
from collections import deque
from copy import deepcopy
from pathlib import Path
from typing import Any

import numpy as np

from . import audio, config, store
from .notes import empty_notes, tidy_transcript
from .notewriter import LiveNoteWorker, finalize_notes


log = logging.getLogger("study.session")


class LiveSession:
    """One recording: audio source -> streaming ASR -> scrolling notes -> final doc."""

    def __init__(
        self,
        session_id: str,
        *,
        title: str,
        source: str,
        source_label: str,
        language: str,
        hint: str,
        transcriber: Any,
        llm: Any,
        device_index: int | None = None,
        file_path: str | None = None,
        file_name: str | None = None,
        delete_upload: bool = False,
        speed: float = 1.0,
    ) -> None:
        self.id = session_id
        self.transcriber = transcriber
        self.llm = llm
        self.lock = threading.RLock()
        self.source = source
        self.device_index = device_index
        self.file_path = file_path
        self.delete_upload = delete_upload
        self.speed = float(speed or 1.0)

        now = time.time()
        self.snapshot: dict[str, Any] = {
            "id": session_id,
            "title": title or "未命名课程",
            "status": "starting",
            "source": source,
            "source_label": source_label,
            "language": language,
            "hint": hint or "",
            "created_at": store.now_iso(),
            "created_ts": now,
            "updated_at": store.now_iso(),
            "started_ts": now,
            "finished_at": None,
            "audio_seconds": 0.0,
            "segments": [],
            "interim": None,
            "notes": empty_notes(),
            "note_status": {"state": "waiting", "message": "正在等待第一段讲解…"},
            "note_cursor": 0,
            "errors": [],
            "error": None,
            "warning": None,
            "file": {"original_name": file_name} if source == "file" else None,
        }
        self.stop_event = threading.Event()
        self.source_done = threading.Event()
        self._aborted = threading.Event()
        self._source_error: str | None = None
        self._fed_seconds = 0.0
        self._last_segment_at = time.monotonic()
        self.asr: Any = None
        self.note_worker: LiveNoteWorker | None = None
        self.source_thread: threading.Thread | None = None
        self.supervisor_thread: threading.Thread | None = None
        self._started = False

    # ------------------------------------------------------------------ #
    # Snapshot / persistence
    # ------------------------------------------------------------------ #
    def _persist_locked(self) -> None:
        try:
            # Transient runtime-only fields must not confuse a later reload.
            store.save_snapshot(self.snapshot)
        except Exception:
            log.exception("could not persist session %s", self.id)

    def export_snapshot(self) -> dict[str, Any]:
        with self.lock:
            out = deepcopy(self.snapshot)
        out["llm"] = self.llm.status_info()
        out["asr"] = self.transcriber.status_info()
        out["model_display"] = config.MODEL_DISPLAY_NAME
        return out

    def _now(self) -> str:
        return store.now_iso()

    # ------------------------------------------------------------------ #
    # Lifecycle
    # ------------------------------------------------------------------ #
    def start(self) -> None:
        if self._started:
            return
        self._started = True
        with self.lock:
            self.snapshot["status"] = "waiting" if self.source == "loopback" else "live"
            self.snapshot["started_ts"] = time.time()
            self._persist_locked()
        self.asr = StreamingASRWrapper(self)
        self.note_worker = LiveNoteWorker(self, self.llm)
        self.note_worker.start()
        self.asr.start()
        target = self._loopback_source if self.source == "loopback" else self._file_source
        self.source_thread = threading.Thread(
            target=target, name=f"source-{self.source}", daemon=True
        )
        self.source_thread.start()
        self.supervisor_thread = threading.Thread(
            target=self._supervise, name="session-supervisor", daemon=True
        )
        self.supervisor_thread.start()

    def request_stop(self) -> dict[str, Any]:
        self.stop_event.set()
        with self.lock:
            if self.snapshot["status"] in ("waiting", "live"):
                self.snapshot["status"] = "finalizing"
                self.snapshot["updated_at"] = self._now()
                self.snapshot["interim"] = None
                self._persist_locked()
        return self.export_snapshot()

    def abort(self) -> None:
        self._aborted.set()
        self.stop_event.set()
        with self.lock:
            if self.snapshot["status"] not in ("done", "error", "interrupted"):
                self.snapshot["status"] = "interrupted"
                self.snapshot["error"] = "应用在记录完成前关闭；已保存未定稿的逐字稿与笔记。"
                self.snapshot["finished_at"] = self._now()
                self.snapshot["interim"] = None
                self._persist_locked()

    # ------------------------------------------------------------------ #
    # Source threads
    # ------------------------------------------------------------------ #
    def _set_progress(self, seconds: float) -> None:
        with self.lock:
            if seconds > self._fed_seconds:
                self._fed_seconds = float(seconds)
            if self._fed_seconds > float(self.snapshot.get("audio_seconds") or 0):
                self.snapshot["audio_seconds"] = round(self._fed_seconds, 2)

    def _mark_live(self) -> None:
        with self.lock:
            if self.snapshot["status"] == "waiting":
                self.snapshot["status"] = "live"
                self.snapshot["updated_at"] = self._now()
                self.snapshot["note_status"] = {
                    "state": "listening",
                    "message": "已听到视频声音，开始转写…",
                }
                self._persist_locked()

    def _source_failed(self, message: str) -> None:
        log.warning("source failed: %s", message)
        with self.lock:
            self._source_error = message
            self.snapshot["error"] = message
            self.snapshot["errors"].append(message)
            self.snapshot["errors"] = self.snapshot["errors"][-8:]
        self.stop_event.set()

    def _loopback_source(self) -> None:
        assert self.asr is not None
        aligned = False
        preroll: deque[np.ndarray] = deque(maxlen=5)  # ~0.25 s
        try:
            from contextlib import closing

            assert self.device_index is not None
            with closing(audio.capture_loopback(int(self.device_index), self.stop_event)) as chunks:
                for chunk in chunks:
                    if self.stop_event.is_set():
                        break
                    if not aligned:
                        preroll.append(chunk)
                        rms = float(np.sqrt(np.mean(np.square(chunk, dtype=np.float64))))
                        if rms < audio.START_RMS:
                            continue
                        aligned = True
                        for c in preroll:
                            self.asr.feed(c)
                        self._set_progress(sum(c.size for c in preroll) / audio.SAMPLE_RATE)
                        preroll.clear()
                        self._mark_live()
                        continue
                    self.asr.feed(chunk)
                    with self.lock:
                        self._fed_seconds += chunk.size / audio.SAMPLE_RATE
                        self.snapshot["audio_seconds"] = round(self._fed_seconds, 2)
            if not aligned and not self.stop_event.is_set():
                self._source_failed(
                    "未检测到正在播放的系统声音。请确认视频正在出声，并选择视频使用的播放设备。"
                )
        except Exception as exc:
            self._source_failed(str(exc))
        finally:
            self.source_done.set()

    def _file_source(self) -> None:
        assert self.asr is not None
        assert self.file_path is not None
        started = time.monotonic()
        fed_samples = 0
        decoder = audio.decode_file_audio(self.file_path)
        try:
            for chunk in decoder:
                if self.stop_event.is_set():
                    break
                fed_samples += int(chunk.size)
                audio_sec = fed_samples / audio.SAMPLE_RATE
                if self.speed > 0:
                    target = started + audio_sec / self.speed
                    delay = target - time.monotonic()
                    if delay > 0 and self.stop_event.wait(delay):
                        break
                if self.stop_event.is_set():
                    break
                self.asr.feed(chunk)
                self._set_progress(audio_sec)
        except Exception as exc:
            self._source_failed(str(exc))
        finally:
            try:
                decoder.close()
            except Exception:
                pass
            if self.delete_upload and self.file_path:
                try:
                    Path(self.file_path).unlink(missing_ok=True)
                except Exception:
                    log.exception("could not remove upload after processing")
            self.source_done.set()

    # ------------------------------------------------------------------ #
    # ASR callbacks
    # ------------------------------------------------------------------ #
    def _on_segment(self, seg: dict[str, Any]) -> None:
        text = tidy_transcript(str(seg.get("text") or "")).strip()
        if not text:
            return
        start = float(seg.get("start") or 0)
        end = float(seg.get("end") or start)
        if end < start:
            start, end = end, start
        with self.lock:
            if self.snapshot["status"] in ("done", "error", "interrupted"):
                return
            segments = self.snapshot["segments"]
            if segments:
                last = segments[-1]
                if last.get("text") == text and abs(float(last.get("start") or 0) - start) < 1.5:
                    return
            item: dict[str, Any] = {
                "id": len(segments),
                "start": round(start, 2),
                "end": round(end, 2),
                "text": text,
            }
            detected = seg.get("detected_language")
            if detected:
                item["detected_language"] = detected
            segments.append(item)
            self.snapshot["interim"] = None
            self.snapshot["audio_seconds"] = round(
                max(float(self.snapshot.get("audio_seconds") or 0), end), 2
            )
            self._last_segment_at = time.monotonic()
            self.snapshot["updated_at"] = self._now()
            self._persist_locked()

    def _on_interim(self, payload: dict[str, Any] | None) -> None:
        with self.lock:
            if self.snapshot["status"] in ("done", "error", "interrupted"):
                return
            self.snapshot["interim"] = payload

    def _on_asr_error(self, message: str, fatal: bool = False) -> None:
        log.warning("ASR error (fatal=%s): %s", fatal, message)
        with self.lock:
            # Avoid filling the persisted list with the same retried message.
            if message not in self.snapshot["errors"][-3:]:
                self.snapshot["errors"].append(message)
                self.snapshot["errors"] = self.snapshot["errors"][-8:]
            if fatal:
                self._source_error = message
                self.snapshot["error"] = message
                self.stop_event.set()
            else:
                self.snapshot["warning"] = message

    # ------------------------------------------------------------------ #
    # Note worker interface
    # ------------------------------------------------------------------ #
    def note_state(self) -> dict[str, Any]:
        with self.lock:
            return {
                "segments": deepcopy(self.snapshot["segments"]),
                "title": self.snapshot["title"],
                "hint": self.snapshot["hint"],
                "language": self.snapshot["language"],
                "notes": deepcopy(self.snapshot["notes"]),
                "idle_seconds": max(0.0, time.monotonic() - self._last_segment_at),
            }

    def apply_live_notes(self, new_notes: dict[str, Any], cursor: int) -> None:
        with self.lock:
            if self.snapshot["notes"].get("finalized"):
                return
            self.snapshot["notes"] = new_notes
            self.snapshot["note_cursor"] = int(cursor)
            self.snapshot["note_status"] = {
                "state": "ok",
                "message": f"刚刚更新 · {time.strftime('%H:%M:%S')}",
            }
            self.snapshot["updated_at"] = self._now()
            if self.snapshot.get("status") not in ("done", "error", "interrupted"):
                self.snapshot["warning"] = None
            self._persist_locked()

    def note_status(self, state: str, message: str) -> None:
        with self.lock:
            self.snapshot["note_status"] = {"state": state, "message": message}

    # ------------------------------------------------------------------ #
    # Supervisor: flush -> stop notes -> finalize -> persist
    # ------------------------------------------------------------------ #
    def _supervise(self) -> None:
        try:
            self.source_done.wait(timeout=24 * 3600)
            if self._aborted.is_set():
                return
            if self.asr is not None:
                self.asr.finish()
                finished = self.asr.wait_done(timeout=150)
                if not finished:
                    self._on_asr_error("语音转写在收尾时超时，已保留已经得到的逐字稿。", False)
            if self._aborted.is_set():
                return
            if self.note_worker is not None:
                stopped = self.note_worker.stop(timeout=30)
                if not stopped:
                    self._on_asr_error("实时整理收尾超时，正在直接生成定稿。", False)
            with self.lock:
                if self._aborted.is_set():
                    return
                self.snapshot["status"] = "finalizing"
                self.snapshot["interim"] = None
                self.snapshot["updated_at"] = self._now()
                self.snapshot["note_status"] = {
                    "state": "finalizing",
                    "message": "整理模型正在把实时草稿整理为完整学案…",
                }
                self._persist_locked()
                had_segments = bool(self.snapshot["segments"])
                source_error = self._source_error
            if not had_segments and source_error:
                with self.lock:
                    if self._aborted.is_set():
                        return
                    self.snapshot["status"] = "error"
                    self.snapshot["error"] = source_error
                    self.snapshot["finished_at"] = self._now()
                    self._persist_locked()
                return

            result = finalize_notes(self, self.llm, timeout_wait=25.0)
            if self._aborted.is_set():
                return
            with self.lock:
                if self.snapshot["status"] == "interrupted":
                    return
                self.snapshot["notes"] = result["notes"]
                warnings = [w for w in (source_error, result.get("warning")) if w]
                if warnings:
                    self.snapshot["warning"] = "；".join(dict.fromkeys(warnings))
                self.snapshot["error"] = None
                suggested = result.get("suggested_title")
                current_title = str(self.snapshot.get("title") or "")
                if suggested and (not current_title or current_title.startswith("未命名课程")):
                    self.snapshot["title"] = suggested[:80]
                self.snapshot["status"] = "done"
                self.snapshot["interim"] = None
                self.snapshot["finished_at"] = self._now()
                self.snapshot["updated_at"] = self._now()
                self.snapshot["note_status"] = {"state": "done", "message": "学案已定稿"}
                self._persist_locked()
        except Exception as exc:
            log.exception("supervisor failed")
            with self.lock:
                if not self._aborted.is_set():
                    self.snapshot["status"] = "error"
                    self.snapshot["error"] = f"收尾失败：{exc}"
                    self.snapshot["finished_at"] = self._now()
                    self._persist_locked()


class StreamingASRWrapper:
    """Lazy import/wrapper so unit tests can exercise session logic without GPU."""

    def __init__(self, session: LiveSession) -> None:
        from .transcribe import StreamingASR

        self._inner = StreamingASR(
            session.transcriber,
            language=session.snapshot["language"],
            hint=session.snapshot["hint"],
            on_segment=session._on_segment,
            on_interim=session._on_interim,
            on_error=session._on_asr_error,
        )

    def start(self) -> None:
        self._inner.start()

    def feed(self, pcm: np.ndarray) -> None:
        self._inner.feed(pcm)

    def finish(self) -> None:
        self._inner.finish()

    def wait_done(self, timeout: float | None = None) -> bool:
        return self._inner.wait_done(timeout)
