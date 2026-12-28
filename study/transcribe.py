from __future__ import annotations

import logging
import os
import queue
import threading
import time
from collections import deque
from typing import Any, Callable

import numpy as np

from . import config
from .audio import FRAME_MS, FRAME_SAMPLES, SAMPLE_RATE, START_RMS, STOP_RMS


log = logging.getLogger("study.transcribe")


class TranscriberUnavailable(RuntimeError):
    pass


def compose_initial_prompt(language: str, hint: str, recent: str) -> str:
    parts: list[str] = []
    if language == "zh":
        parts.append("以下是课堂讲解的逐字稿，请使用简体中文。")
    elif language == "en":
        parts.append("The following is a lecture transcript.")
    if hint:
        parts.append("主题与术语参考：" + hint.strip()[:240])
    if recent:
        parts.append("前文：" + recent[-260:])
    return " ".join(parts)[:600]


class TranscriberManager:
    """Load one faster-whisper model and serialize access to it."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._load_lock = threading.Lock()
        self.status = "idle"
        self.message = "语音模型尚未加载"
        self.device = config.ASR_DEVICE
        self.compute_type = config.ASR_COMPUTE
        self.model = None
        self.loaded_at: float | None = None
        self.load_seconds: float | None = None
        self.cuda_error: str | None = None
        self._preload_thread: threading.Thread | None = None

    def status_info(self) -> dict[str, Any]:
        with self._lock:
            return {
                "status": self.status,
                "message": self.message,
                "device": self.device,
                "compute_type": self.compute_type,
                "model": config.WHISPER_DISPLAY_NAME,
                "load_seconds": self.load_seconds,
                "cuda_error": self.cuda_error,
            }

    def preload(self) -> None:
        with self._lock:
            if self._preload_thread and self._preload_thread.is_alive():
                return
            self._preload_thread = threading.Thread(
                target=self._quiet_load, name="whisper-preload", daemon=True
            )
            self._preload_thread.start()

    def _quiet_load(self) -> None:
        try:
            self.ensure_loaded()
        except Exception:
            log.exception("Whisper preload failed")

    def ensure_loaded(self):
        with self._lock:
            if self.status == "ready" and self.model is not None:
                return self.model
        with self._load_lock:
            with self._lock:
                if self.status == "ready" and self.model is not None:
                    return self.model
                if self.status == "error":
                    raise TranscriberUnavailable(self.message)
                self.status = "loading"
                self.message = "正在加载语音模型…"
            started = time.monotonic()
            try:
                model, device, compute = self._load_and_warm()
            except Exception as exc:
                with self._lock:
                    self.status = "error"
                    self.message = f"语音模型加载失败：{exc}"
                raise TranscriberUnavailable(self.message) from exc
            with self._lock:
                self.model = model
                self.device = device
                self.compute_type = compute
                self.status = "ready"
                self.message = (
                    "语音模型已就绪"
                    if device == "cuda"
                    else "CUDA 不可用，已改用 CPU 转写（速度较慢）"
                )
                self.loaded_at = time.time()
                self.load_seconds = round(time.monotonic() - started, 2)
            return model

    def _load_and_warm(self):
        config.ensure_dirs()
        if not (config.WHISPER_DIR / "model.bin").is_file():
            raise RuntimeError(
                "找不到 Whisper 模型文件，请先运行 scripts\\setup_assets.py"
            )
        config.prepare_cuda_dll_paths()
        from faster_whisper import WhisperModel

        attempts: list[tuple[str, str]] = []
        if config.ASR_DEVICE == "cuda":
            attempts.append(("cuda", config.ASR_COMPUTE or "int8_float16"))
        attempts.append(("cpu", config.ASR_CPU_COMPUTE or "int8"))
        errors: list[str] = []
        for device, compute in attempts:
            try:
                kwargs: dict[str, Any] = {}
                if device == "cpu":
                    kwargs["cpu_threads"] = max(4, min(12, (os.cpu_count() or 8) // 2))
                model = WhisperModel(
                    str(config.WHISPER_DIR),
                    device=device,
                    compute_type=compute,
                    **kwargs,
                )
                # A short dummy inference triggers all GPU kernels, exposing
                # missing cuDNN/cuBLAS DLLs now rather than mid-lecture.
                silent = np.zeros(SAMPLE_RATE, dtype=np.float32)
                try:
                    segments, _info = model.transcribe(
                        silent,
                        language="zh",
                        beam_size=1,
                        vad_filter=False,
                        condition_on_previous_text=False,
                        without_timestamps=True,
                    )
                    list(segments)
                except Exception as exc:
                    errors.append(f"{device}: warmup failed: {exc}")
                    continue
                log.info("Whisper ready on %s (%s)", device, compute)
                return model, device, compute
            except Exception as exc:
                msg = f"{device}: {type(exc).__name__}: {exc}"
                errors.append(msg)
                log.warning("Whisper load attempt failed: %s", msg)
                if device == "cuda":
                    with self._lock:
                        self.cuda_error = msg
                continue
        raise RuntimeError("；".join(errors[-2:]))

    def transcribe(
        self,
        audio: np.ndarray,
        *,
        language: str = "zh",
        initial_prompt: str = "",
        preview: bool = False,
    ) -> list[dict[str, Any]]:
        model = self.ensure_loaded()
        lang = None if language in ("", "auto", None) else language
        kwargs: dict[str, Any] = {
            "language": lang,
            "task": "transcribe",
            "beam_size": 1,
            "best_of": 1,
            "temperature": 0.0,
            "condition_on_previous_text": False,
            "word_timestamps": False,
            "vad_filter": True,
            "vad_parameters": {"min_silence_duration_ms": 250, "speech_pad_ms": 120},
        }
        if initial_prompt and not preview:
            kwargs["initial_prompt"] = initial_prompt
        if preview:
            kwargs["without_timestamps"] = True
            kwargs["max_new_tokens"] = 160
        segments, info = model.transcribe(np.ascontiguousarray(audio, dtype=np.float32), **kwargs)
        out: list[dict[str, Any]] = []
        for seg in segments:
            text = (seg.text or "").strip()
            if not text:
                continue
            out.append(
                {
                    "start": max(0.0, float(seg.start or 0.0)),
                    "end": max(0.0, float(seg.end or 0.0)),
                    "text": text,
                }
            )
        # info.language is useful when automatic detection was requested.
        if out and hasattr(info, "language"):
            out[0]["detected_language"] = getattr(info, "language", None)
        return out


class StreamingASR:
    """Energy-gated utterance segmenter + rolling faster-whisper worker.

    * feed(pcm) accepts 16 kHz mono float32 blocks from any source.
    * ASR finals are emitted in order via on_segment. Previews only update
      the ephemeral on_interim display.
    """

    END_SILENCE_FRAMES = 28  # 0.56 s
    PRE_ROLL_FRAMES = 10  # 0.20 s
    MAX_UTTER_SEC = 12.0
    MIN_UTTER_SEC = 0.12
    PREVIEW_EVERY_SEC = 1.1

    def __init__(
        self,
        transcriber: TranscriberManager,
        *,
        language: str = "zh",
        hint: str = "",
        on_segment: Callable[[dict[str, Any]], None],
        on_interim: Callable[[dict[str, Any] | None], None],
        on_error: Callable[..., None] | None = None,
    ) -> None:
        self.transcriber = transcriber
        self.language = language
        self.hint = (hint or "").strip()
        self.on_segment = on_segment
        self.on_interim = on_interim
        self.on_error = on_error or (lambda _msg: None)

        self._audio_q: queue.Queue[np.ndarray | None] = queue.Queue()
        self._final_q: queue.Queue[dict[str, Any]] = queue.Queue()
        self._cv = threading.Condition(threading.RLock())
        self._input_finished = False
        self._segmenter_done = False
        self._worker_done = threading.Event()
        self._fatal_error: str | None = None

        # Segmenter state
        self._pending = np.zeros(0, dtype=np.float32)
        self._frame_index = 0
        self._active = False
        self._active_id = 0
        self._active_start_frame = 0
        self._active_frames: list[np.ndarray] = []
        self._last_speech_pos = 0
        self._silence_run = 0
        self._preroll: deque[tuple[int, np.ndarray]] = deque(maxlen=self.PRE_ROLL_FRAMES)
        self._last_preview_at = 0.0
        self._last_preview_frames = -1
        self._recent_text = ""
        self._segmenter_thread = threading.Thread(
            target=self._segmenter_loop, name="asr-segmenter", daemon=True
        )
        self._worker_thread = threading.Thread(
            target=self._asr_loop, name="asr-worker", daemon=True
        )

    def start(self) -> None:
        self._worker_thread.start()
        self._segmenter_thread.start()

    def feed(self, pcm: np.ndarray) -> None:
        if pcm is None or pcm.size == 0:
            return
        self._audio_q.put(np.asarray(pcm, dtype=np.float32).reshape(-1))

    def finish(self) -> None:
        with self._cv:
            if self._input_finished:
                return
            self._input_finished = True
        self._audio_q.put(None)

    def wait_done(self, timeout: float | None = None) -> bool:
        return self._worker_done.wait(timeout)

    @property
    def fatal_error(self) -> str | None:
        return self._fatal_error

    # ------------------------------------------------------------------ #
    # Segmenter
    # ------------------------------------------------------------------ #
    def _segmenter_loop(self) -> None:
        try:
            while True:
                item = self._audio_q.get()
                if item is None:
                    self._flush_active()
                    break
                self._process_audio(item)
        except Exception as exc:
            log.exception("segmenter failed")
            self.on_error(f"分段失败：{exc}", False)
        finally:
            with self._cv:
                self._segmenter_done = True
                self._cv.notify_all()
            log.debug("segmenter done")

    def _process_audio(self, chunk: np.ndarray) -> None:
        data = np.concatenate([self._pending, chunk]) if self._pending.size else chunk
        n_full = (data.size // FRAME_SAMPLES) * FRAME_SAMPLES
        if n_full == 0:
            self._pending = data
            return
        self._pending = data[n_full:].copy()
        for off in range(0, n_full, FRAME_SAMPLES):
            frame = data[off : off + FRAME_SAMPLES].copy()
            idx = self._frame_index
            self._frame_index += 1
            energy = float(np.sqrt(np.mean(np.square(frame, dtype=np.float64))))
            if not self._active:
                if energy >= START_RMS:
                    self._start_utterance(idx, frame)
                else:
                    self._preroll.append((idx, frame))
                continue

            self._active_frames.append(frame)
            if energy >= STOP_RMS:
                self._last_speech_pos = len(self._active_frames) - 1
                self._silence_run = 0
            else:
                self._silence_run += 1

            duration_sec = len(self._active_frames) * FRAME_MS / 1000.0
            if self._silence_run >= self.END_SILENCE_FRAMES:
                cut_count = min(len(self._active_frames), self._last_speech_pos + 3)
                self._emit_active(cut_count)
                self._reset_utterance()
            elif duration_sec >= self.MAX_UTTER_SEC:
                self._emit_active(len(self._active_frames))
                self._reset_utterance()
        with self._cv:
            self._cv.notify_all()

    def _start_utterance(self, idx: int, frame: np.ndarray) -> None:
        self._active = True
        self._active_id += 1
        self._active_frames = [f for _, f in self._preroll]
        self._active_frames.append(frame)
        self._active_start_frame = self._preroll[0][0] if self._preroll else idx
        self._preroll.clear()
        self._last_speech_pos = len(self._active_frames) - 1
        self._silence_run = 0
        self._last_preview_at = 0.0
        self._last_preview_frames = -1

    def _reset_utterance(self) -> None:
        self._active = False
        self._active_frames = []
        self._last_speech_pos = 0
        self._silence_run = 0
        self._last_preview_at = 0.0
        self._last_preview_frames = -1

    def _emit_active(self, cut_count: int) -> None:
        if not self._active or cut_count <= 0:
            return
        frames = self._active_frames[:cut_count]
        duration = len(frames) * FRAME_MS / 1000.0
        if duration < self.MIN_UTTER_SEC:
            return
        audio = np.concatenate(frames).astype(np.float32, copy=False)
        self._final_q.put(
            {
                "utt_id": self._active_id,
                "audio": audio,
                "start": self._active_start_frame * FRAME_MS / 1000.0,
                "end": (self._active_start_frame + len(frames)) * FRAME_MS / 1000.0,
            }
        )

    def _flush_active(self) -> None:
        if not self._active:
            return
        cut = min(len(self._active_frames), self._last_speech_pos + 3)
        if cut <= 0:
            cut = len(self._active_frames)
        self._emit_active(cut)
        self._reset_utterance()

    def _maybe_preview_snapshot(self) -> dict[str, Any] | None:
        with self._cv:
            if not self._active:
                return None
            n = len(self._active_frames)
            if n < 40 or n == self._last_preview_frames:
                return None
            now = time.monotonic()
            if now - self._last_preview_at < self.PREVIEW_EVERY_SEC:
                return None
            self._last_preview_at = now
            self._last_preview_frames = n
            frames = list(self._active_frames)
            return {
                "utt_id": self._active_id,
                "audio": np.concatenate(frames).astype(np.float32, copy=False),
                "start": self._active_start_frame * FRAME_MS / 1000.0,
                "end": (self._active_start_frame + n) * FRAME_MS / 1000.0,
            }

    def _preview_is_current(self, utt_id: int) -> bool:
        with self._cv:
            return self._active and self._active_id == utt_id

    # ------------------------------------------------------------------ #
    # ASR worker
    # ------------------------------------------------------------------ #
    def _asr_loop(self) -> None:
        try:
            while True:
                final_item: dict[str, Any] | None = None
                try:
                    final_item = self._final_q.get(timeout=0.03)
                except queue.Empty:
                    pass

                if final_item is not None:
                    self._process_final(final_item)
                    continue

                with self._cv:
                    done = self._segmenter_done
                if done:
                    # final_q is empty (checked above). No more work will arrive.
                    break

                preview = self._maybe_preview_snapshot()
                if preview is not None:
                    self._process_preview(preview)
        except Exception as exc:
            log.exception("ASR worker failed")
            self._fatal_error = f"{type(exc).__name__}: {exc}"
            self.on_error(f"语音转写失败：{self._fatal_error}", True)
        finally:
            self._worker_done.set()
            log.debug("ASR worker done")

    def _build_prompt(self) -> str:
        return compose_initial_prompt(self.language, self.hint, self._recent_text)

    def _process_final(self, item: dict[str, Any]) -> None:
        try:
            segments = self.transcriber.transcribe(
                item["audio"],
                language=self.language,
                initial_prompt=self._build_prompt(),
                preview=False,
            )
        except TranscriberUnavailable as exc:
            self._fatal_error = str(exc)
            self.on_error(str(exc), True)
            return
        except Exception as exc:
            log.exception("final transcription failed")
            self.on_error(f"这一段转写失败，已跳过：{exc}", False)
            self.on_interim(None)
            return

        base_start = float(item["start"])
        max_end = float(item["end"]) + 0.05
        committed = 0
        for seg in segments:
            text = str(seg.get("text") or "").strip()
            if not text:
                continue
            s = max(0.0, base_start + float(seg.get("start") or 0.0))
            e = max(s, min(max_end, base_start + float(seg.get("end") or 0.0)))
            if item["utt_id"] is None:
                continue
            self.on_segment(
                {
                    "start": round(s, 3),
                    "end": round(e, 3),
                    "text": text,
                    "detected_language": seg.get("detected_language"),
                }
            )
            committed += 1
        self.on_interim(None)
        self._last_preview_frames = -1
        if committed:
            # Recent transcript acts as a light prompt for names and continuity.
            self._recent_text = (self._recent_text + " " + " ".join(
                str(s.get("text") or "") for s in segments
            )).strip()[-360:]

    def _process_preview(self, item: dict[str, Any]) -> None:
        try:
            segments = self.transcriber.transcribe(
                item["audio"],
                language=self.language,
                initial_prompt="",
                preview=True,
            )
        except TranscriberUnavailable as exc:
            self._fatal_error = str(exc)
            self.on_error(str(exc), True)
            return
        except Exception as exc:
            log.debug("preview transcription failed: %s", exc)
            return
        if not self._preview_is_current(int(item["utt_id"])):
            return
        text = " ".join(str(s.get("text") or "").strip() for s in segments).strip()
        if text:
            self.on_interim({"text": text, "since": round(float(item["start"]), 2)})
        else:
            self.on_interim(None)
