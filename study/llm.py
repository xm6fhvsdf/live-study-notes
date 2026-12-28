from __future__ import annotations

import json
import logging
import os
import shlex
import socket
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

import httpx

from . import config


log = logging.getLogger("study.llm")


class LLMError(RuntimeError):
    pass


class LLMNotReady(LLMError):
    pass


def extract_json_object(text: str) -> dict[str, Any]:
    if not isinstance(text, str) or not text.strip():
        raise LLMError("模型返回了空内容")
    raw = text.strip()
    if raw.startswith("```"):
        raw = raw.strip("`")
        first_nl = raw.find("\n")
        if first_nl != -1:
            raw = raw[first_nl + 1 :]
        if raw.rstrip().endswith("```"):
            raw = raw.rstrip()[:-3]
    candidates = [raw]
    start, end = raw.find("{"), raw.rfind("}")
    if start != -1 and end > start:
        candidates.append(raw[start : end + 1])
    last_err: Exception | None = None
    for candidate in candidates:
        try:
            value = json.loads(candidate)
            if isinstance(value, dict):
                return value
        except Exception as exc:
            last_err = exc
    raise LLMError(f"模型返回的 JSON 无法解析：{last_err}")


class LocalLLM:
    """Manage the local llama.cpp server and its OpenAI-compatible endpoint."""

    def __init__(self) -> None:
        self.port = int(config.LLM_PORT)
        self.external = bool(config.LLM_BASE_URL)
        self.base_url = (
            config.LLM_BASE_URL if self.external else f"http://127.0.0.1:{self.port}/v1"
        ).rstrip("/")
        self.root_url = self.base_url[:-3] if self.base_url.endswith("/v1") else self.base_url
        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self.status = "idle"
        self.message = "整理模型尚未启动"
        self.model_id: str | None = None
        self.pid: int | None = None
        self.started_at: float | None = None
        self.error: str | None = None
        self.log_path = config.LOG_DIR / "llama-server.log"
        self._proc: subprocess.Popen[bytes] | None = None
        self._thread: threading.Thread | None = None
        self._spawned = False

    # ------------------------------------------------------------------ #
    # Process lifecycle
    # ------------------------------------------------------------------ #
    def start_async(self) -> None:
        with self._lock:
            if self._thread and self._thread.is_alive():
                return
            if self.status == "ready":
                return
            self._thread = threading.Thread(
                target=self._start_worker, name="llm-start", daemon=True
            )
            self._thread.start()

    def _set(self, status: str, message: str, *, error: str | None = None) -> None:
        with self._lock:
            self.status = status
            self.message = message
            if error is not None:
                self.error = error

    def status_info(self) -> dict[str, Any]:
        with self._lock:
            return {
                "status": self.status,
                "message": self.message,
                "model": config.MODEL_DISPLAY_NAME,
                "endpoint": self.base_url,
                "pid": self.pid,
                "external": self.external,
                "error": self.error,
            }

    def is_ready(self) -> bool:
        with self._lock:
            return self.status == "ready"

    def _probe_models(self, timeout: float = 2.0) -> dict[str, Any] | None:
        try:
            r = httpx.get(
                self.base_url + "/models",
                timeout=timeout,
                trust_env=False,
                headers={"Accept": "application/json"},
            )
            if r.status_code == 200:
                data = r.json()
                models = data.get("data") or []
                if models:
                    mid = models[0].get("id") or models[0].get("name")
                    if mid:
                        return {"id": str(mid)}
                return {"id": "local-model"}
        except Exception:
            return None
        return None

    def _health_ok(self, timeout: float = 1.5) -> bool:
        try:
            r = httpx.get(self.root_url + "/health", timeout=timeout, trust_env=False)
            return r.status_code == 200
        except Exception:
            return False

    def _start_worker(self) -> None:
        self._set("starting", "正在连接本地整理模型…")
        if self.external:
            deadline = time.monotonic() + 25
            while time.monotonic() < deadline and not self._stop_event.is_set():
                probe = self._probe_models()
                if probe:
                    with self._lock:
                        self.model_id = probe["id"]
                    self._set("ready", "已连接本地整理模型")
                    return
                time.sleep(0.7)
            self._set("error", "无法连接 STUDY_LLM_BASE_URL 指定的本地模型服务")
            return

        # Reuse an already-running server on the configured port if it is healthy.
        existing = self._probe_models(timeout=1.5)
        if existing:
            with self._lock:
                self.model_id = existing["id"]
            self._set("ready", "已连接正在运行的本地整理模型")
            return

        exe = config.llama_server_exe()
        if exe is None:
            self._set(
                "missing",
                "缺少 llama.cpp 运行文件，请先运行 scripts\\setup_assets.py",
            )
            return
        if not config.QWEN_MODEL.is_file():
            self._set(
                "missing",
                "缺少 Qwen 模型文件，请先运行 scripts\\setup_assets.py",
            )
            return

        config.LOG_DIR.mkdir(parents=True, exist_ok=True)
        cmd = self._build_command(exe)
        env = os.environ.copy()
        # Give llama.cpp its own DLL folders (CUDA runtime, ggml backends).
        vendor_dir = config.VENDOR_LLAMA_DIR
        dll_dirs: list[str] = []
        if vendor_dir.exists():
            for d in vendor_dir.rglob("*"):
                if d.is_dir() and any(d.glob("*.dll")):
                    dll_dirs.append(str(d))
        env["PATH"] = os.pathsep.join(dll_dirs + [env.get("PATH", "")])
        try:
            log_file = open(self.log_path, "ab")
            log_file.write(
                ("\n\n=== " + time.strftime("%Y-%m-%d %H:%M:%S") + " ===\n").encode("utf-8")
            )
            log_file.flush()
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            self._proc = subprocess.Popen(
                cmd,
                cwd=str(exe.parent),
                stdout=log_file,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                env=env,
                creationflags=creationflags,
            )
            log_file.close()
        except Exception as exc:
            self._set("error", f"无法启动本地整理模型：{exc}", error=str(exc))
            return

        with self._lock:
            self.pid = self._proc.pid
            self._spawned = True
            self.started_at = time.time()
        log.info("llama-server started pid=%s cmd=%s", self._proc.pid, cmd)
        self._set("starting", "本地整理模型正在加载（首次约需 10–30 秒）…")

        deadline = time.monotonic() + float(os.environ.get("STUDY_LLM_START_TIMEOUT", "240"))
        while time.monotonic() < deadline and not self._stop_event.is_set():
            if self._proc.poll() is not None:
                tail = self._log_tail()
                self._set(
                    "error",
                    f"本地整理模型启动失败（退出码 {self._proc.returncode}）。详见 data\\logs\\llama-server.log",
                    error=tail or "llama-server exited",
                )
                return
            if self._health_ok():
                probe = self._probe_models(timeout=3.0) or {"id": "local-model"}
                with self._lock:
                    self.model_id = probe["id"]
                self._set("ready", "本地整理模型已就绪")
                log.info("llama-server ready model=%s", self.model_id)
                return
            time.sleep(0.7)
        if not self._stop_event.is_set():
            self._set("error", "本地整理模型加载超时，请查看 data\\logs\\llama-server.log")

    def _build_command(self, exe: Path) -> list[str]:
        threads = max(4, min(8, (os.cpu_count() or 8) // 2))
        cmd = [
            str(exe),
            "-m",
            str(config.QWEN_MODEL),
            "--host",
            config.HOST,
            "--port",
            str(self.port),
            "-c",
            str(config.llm_context_size()),
            "-ngl",
            "99",
            "-t",
            str(threads),
            "-np",
            "1",
            "-fa",
            "on",
            "-ctk",
            "q8_0",
            "-ctv",
            "q8_0",
            "--no-webui",
        ]
        extra = os.environ.get("STUDY_LLM_ARGS", "").strip()
        if extra:
            cmd.extend(shlex.split(extra, posix=False))
        return cmd

    def _log_tail(self, chars: int = 1200) -> str:
        try:
            raw = self.log_path.read_bytes()
            return raw[-chars:].decode("utf-8", errors="replace")
        except Exception:
            return ""

    def stop(self) -> None:
        self._stop_event.set()
        proc = self._proc
        if proc is not None and self._spawned and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=8)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
        with self._lock:
            if self._spawned:
                self.status = "stopped"
                self.message = "本地整理模型已停止"

    # ------------------------------------------------------------------ #
    # OpenAI-compatible chat
    # ------------------------------------------------------------------ #
    def chat_json(
        self,
        *,
        name: str,
        schema: dict[str, Any],
        messages: list[dict[str, str]],
        max_tokens: int = 700,
        temperature: float = 0.2,
    ) -> dict[str, Any]:
        if not self.is_ready():
            raise LLMNotReady(self.message or "本地整理模型尚未就绪")
        with self._lock:
            model_id = self.model_id or "local-model"
        base_payload: dict[str, Any] = {
            "model": model_id,
            "messages": messages,
            "max_tokens": int(max_tokens),
            "temperature": float(temperature),
            "top_p": 0.9,
            "stream": False,
        }
        response_format = {
            "type": "json_schema",
            "json_schema": {"name": name, "strict": True, "schema": schema},
        }
        timeout = httpx.Timeout(connect=5.0, read=240.0, write=30.0, pool=5.0)
        with httpx.Client(timeout=timeout, trust_env=False) as client:
            try:
                r = client.post(
                    self.base_url + "/chat/completions",
                    json={**base_payload, "response_format": response_format},
                )
            except Exception as exc:
                raise LLMError(f"调用本地整理模型失败：{exc}") from exc
            if r.status_code != 200 and r.status_code in (400, 422, 500):
                # Older llama.cpp servers may not understand json_schema. The
                # prompt already asks for JSON, so retry once without grammar.
                log.info("json_schema request failed (%s), retrying plain JSON", r.status_code)
                fallback_messages = list(messages)
                fallback_messages.append(
                    {"role": "system", "content": "必须只输出一个合法 JSON 对象，不要代码块或解释。"}
                )
                try:
                    r = client.post(
                        self.base_url + "/chat/completions",
                        json={**base_payload, "messages": fallback_messages},
                    )
                except Exception as exc:
                    raise LLMError(f"调用本地整理模型失败：{exc}") from exc
            if r.status_code != 200:
                body = r.text[:500].replace("\n", " ")
                raise LLMError(f"本地整理模型返回 HTTP {r.status_code}：{body}")
            try:
                data = r.json()
                message = data["choices"][0]["message"]
                content = message.get("content") or ""
                if isinstance(content, list):
                    content = "".join(
                        str(p.get("text") or "") for p in content if isinstance(p, dict)
                    )
                try:
                    return extract_json_object(content)
                except LLMError as exc:
                    log.warning("invalid JSON from model: %r", content[:600])
                    raise LLMError(
                        f"{exc}；模型开头：{content[:180]!r}"
                    ) from exc
            except LLMError:
                raise
            except Exception as exc:
                raise LLMError(f"无法解析本地整理模型的响应：{exc}") from exc
