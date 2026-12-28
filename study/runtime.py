from __future__ import annotations

import logging
import os
import secrets
import shutil
import subprocess
import threading
import time
from copy import deepcopy
from pathlib import Path
from typing import Any

from . import audio, config, store
from .llm import LocalLLM
from .notes import clean_text
from .session import LiveSession
from .transcribe import TranscriberManager


log = logging.getLogger("study.runtime")


class RuntimeConflict(RuntimeError):
    pass


class RuntimeBadRequest(ValueError):
    pass


class RuntimeNotFound(LookupError):
    pass


class Runtime:
    def __init__(self) -> None:
        self.transcriber = TranscriberManager()
        self.llm = LocalLLM()
        self.lock = threading.RLock()
        self.current: LiveSession | None = None
        self.token = os.environ.get("STUDY_API_TOKEN") or secrets.token_urlsafe(24)
        self.audio_devices: list[dict[str, Any]] = []
        self.audio_error: str | None = None
        self.audio_refreshed_at: float = 0.0
        self.hardware: dict[str, Any] = {"gpu": None, "vram_gb": None}
        self._started = False

    # ------------------------------------------------------------------ #
    # Lifecycle
    # ------------------------------------------------------------------ #
    def startup(self) -> None:
        if self._started:
            return
        self._started = True
        config.ensure_dirs()
        self._mark_stale_sessions()
        self.refresh_audio()
        self.hardware = self._detect_hardware()
        # Load the speech model first. On an 8 GB GPU the two models still fit
        # together, but avoiding a simultaneous first allocation is safer.
        threading.Thread(
            target=self._preload_models, name="model-preload", daemon=True
        ).start()

    def _preload_models(self) -> None:
        try:
            self.transcriber.ensure_loaded()
        except Exception:
            log.exception("speech model preload failed")
        self.llm.start_async()

    def shutdown(self) -> None:
        current = self.current
        if current is not None:
            try:
                st = current.export_snapshot().get("status")
                if st in config.SESSION_ACTIVE_STATUSES:
                    current.abort()
            except Exception:
                log.exception("could not abort active session during shutdown")
        try:
            self.llm.stop()
        except Exception:
            log.exception("could not stop llm server")

    def _mark_stale_sessions(self) -> None:
        for p in config.SESSION_DIR.glob("*/session.json"):
            try:
                snap = store.load_snapshot(p.parent.name)
                if not snap:
                    continue
                if snap.get("status") in config.SESSION_ACTIVE_STATUSES:
                    snap["status"] = "interrupted"
                    snap["interim"] = None
                    snap["error"] = "上次运行在记录完成前结束；已保留现有的逐字稿与实时笔记。"
                    snap["finished_at"] = snap.get("finished_at") or store.now_iso()
                    store.save_snapshot(snap)
            except Exception:
                continue

    def _detect_hardware(self) -> dict[str, Any]:
        result: dict[str, Any] = {"gpu": None, "vram_gb": None}
        exe = shutil.which("nvidia-smi")
        if not exe:
            return result
        try:
            raw = subprocess.run(
                [exe, "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"],
                capture_output=True,
                text=True,
                timeout=6,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            ).stdout.strip().splitlines()
            if raw and "," in raw[0]:
                name, mem = raw[0].split(",", 1)
                result["gpu"] = name.strip()
                try:
                    result["vram_gb"] = round(float(mem.strip()) / 1024.0, 1)
                except Exception:
                    pass
        except Exception:
            pass
        return result

    def refresh_audio(self, force: bool = False) -> None:
        with self.lock:
            if not force and (time.monotonic() - self.audio_refreshed_at) < 8:
                return
        info = audio.list_loopback_devices()
        with self.lock:
            self.audio_devices = info.get("devices") or []
            self.audio_error = info.get("error")
            self.audio_refreshed_at = time.monotonic()

    def _audio_meta(self) -> dict[str, Any]:
        with self.lock:
            return {
                "devices": deepcopy(self.audio_devices),
                "error": self.audio_error,
                "refreshed_at": self.audio_refreshed_at,
            }

    # ------------------------------------------------------------------ #
    # Meta / history
    # ------------------------------------------------------------------ #
    def history(self, limit: int = 24) -> list[dict[str, Any]]:
        return store.list_session_summaries(limit=limit)

    def meta(self) -> dict[str, Any]:
        with self.lock:
            current = self.current
            active_id = (
                current.id
                if current is not None
                and current.export_snapshot().get("status") in config.SESSION_ACTIVE_STATUSES
                else None
            )
        return {
            "app": {
                "name": "随堂记",
                "version": "0.1.0",
                "tagline": "正在播放什么，就记下什么。",
            },
            "asr": self.transcriber.status_info(),
            "llm": self.llm.status_info(),
            "audio": self._audio_meta(),
            "hardware": self.hardware,
            "history": self.history(),
            "active_session_id": active_id,
            "demo_available": self.demo_path().is_file(),
        }

    def demo_path(self) -> Path:
        return config.DEMO_DIR / "demo.wav"

    def get_session(self, session_id: str) -> dict[str, Any]:
        with self.lock:
            current = self.current
        if current is not None and current.id == session_id:
            return current.export_snapshot()
        snap = store.load_snapshot(session_id)
        if snap is None:
            raise RuntimeNotFound("找不到这次课程记录。")
        snap["llm"] = self.llm.status_info()
        snap["asr"] = self.transcriber.status_info()
        return snap

    def _ensure_no_active(self) -> None:
        current = self.current
        if current is not None:
            status = current.export_snapshot().get("status")
            if status in config.SESSION_ACTIVE_STATUSES:
                raise RuntimeConflict("已经有一次课程正在记录或定稿，请先结束它。")

    def _choose_device(self, device_index: Any) -> dict[str, Any]:
        with self.lock:
            devices = list(self.audio_devices)
        if not devices:
            self.refresh_audio(force=True)
            with self.lock:
                devices = list(self.audio_devices)
        if not devices:
            raise RuntimeBadRequest(
                "没有检测到可用的 Windows 系统声音回环设备。请先让电脑通过扬声器或耳机播放声音。"
            )
        if device_index is None or device_index == "":
            chosen = devices[0]
            return chosen
        try:
            idx = int(device_index)
        except Exception as exc:
            raise RuntimeBadRequest("所选系统声音设备无效。") from exc
        for dev in devices:
            if int(dev.get("index", -1)) == idx:
                return dev
        self.refresh_audio(force=True)
        with self.lock:
            devices = list(self.audio_devices)
        for dev in devices:
            if int(dev.get("index", -1)) == idx:
                return dev
        raise RuntimeBadRequest("找不到所选的系统声音设备，请刷新设备列表后再试。")

    @staticmethod
    def _language(value: Any) -> str:
        lang = str(value or "zh").strip().lower()
        if lang not in ("zh", "en", "auto"):
            raise RuntimeBadRequest("不支持的课程语言选项。")
        return lang

    # ------------------------------------------------------------------ #
    # Create sessions
    # ------------------------------------------------------------------ #
    def start_loopback(self, payload: dict[str, Any]) -> dict[str, Any]:
        with self.lock:
            self._ensure_no_active()
            dev = self._choose_device(payload.get("device_index"))
            language = self._language(payload.get("language"))
            title = clean_text(payload.get("title"), 80) or "未命名课程"
            hint = clean_text(payload.get("hint"), 400)
            sid = store.new_session_id()
            session = LiveSession(
                sid,
                title=title,
                source="loopback",
                source_label=f"系统声音 · {dev.get('display_name') or dev.get('name')}",
                language=language,
                hint=hint,
                transcriber=self.transcriber,
                llm=self.llm,
                device_index=int(dev.get("index")),
            )
            self.current = session
            try:
                session.start()
            except Exception:
                self.current = None
                raise
            return session.export_snapshot()

    def start_file(
        self,
        *,
        file_path: str | os.PathLike[str],
        original_name: str,
        title: str = "",
        language: str = "zh",
        hint: str = "",
        speed: float | None = None,
        delete_upload: bool = True,
    ) -> dict[str, Any]:
        path = Path(file_path)
        if not path.is_file():
            raise RuntimeBadRequest("上传的音视频文件不存在。")
        with self.lock:
            self._ensure_no_active()
            lang = self._language(language)
            safe_original = store.safe_filename(original_name, "课程文件")
            default_title = Path(safe_original).stem or "未命名课程"
            title_clean = clean_text(title, 80) or clean_text(default_title, 80)
            hint_clean = clean_text(hint, 400)
            if speed is None:
                speed = config.FILE_SPEED_DEFAULT
            try:
                speed_val = float(speed)
            except Exception:
                speed_val = 1.0
            speed_val = max(0.25, min(speed_val, 8.0))
            sid = store.new_session_id()
            session = LiveSession(
                sid,
                title=title_clean or "未命名课程",
                source="file",
                source_label=f"本地文件 · {safe_original}",
                language=lang,
                hint=hint_clean,
                transcriber=self.transcriber,
                llm=self.llm,
                file_path=str(path.resolve()),
                file_name=safe_original,
                delete_upload=delete_upload,
                speed=speed_val,
            )
            self.current = session
            try:
                session.start()
            except Exception:
                self.current = None
                raise
            return session.export_snapshot()

    def start_demo(self, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        path = self.demo_path()
        if not path.is_file():
            raise RuntimeBadRequest("示例音频尚未安装，请先运行 scripts\\setup_assets.py 或 scripts\\make_demo.py。")
        payload = payload or {}
        return self.start_file(
            file_path=path,
            original_name="示例课：梯度下降与学习率.wav",
            title=clean_text(payload.get("title"), 80) or "示例课：梯度下降与学习率",
            language=clean_text(payload.get("language"), 8) or "zh",
            hint=clean_text(payload.get("hint"), 400)
            or "梯度下降、损失函数、学习率、步长、凸函数、局部最小值",
            delete_upload=False,
        )

    def request_stop(self, session_id: str) -> dict[str, Any]:
        with self.lock:
            current = self.current
        if current is None or current.id != session_id:
            snap = store.load_snapshot(session_id)
            if snap is None:
                raise RuntimeNotFound("找不到这次课程记录。")
            return snap
        return current.request_stop()

    def snapshot(self, session_id: str) -> dict[str, Any]:
        return self.get_session(session_id)
