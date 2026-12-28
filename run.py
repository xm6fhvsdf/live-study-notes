from __future__ import annotations

import logging
import os
import socket
import sys
import threading
import time
import urllib.request
import webbrowser


ROOT = os.path.dirname(os.path.abspath(__file__))


def _port_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind(("127.0.0.1", port))
            return True
        except OSError:
            return False


def _find_port(start: int, *, skip: set[int] | None = None) -> int:
    skip = skip or set()
    for port in range(start, start + 80):
        if port not in skip and _port_free(port):
            return port
    raise RuntimeError(f"找不到可用端口（从 {start} 开始）")


def _llm_answers(port: int) -> bool:
    """True when something speaking the OpenAI API already listens here."""
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(f"http://127.0.0.1:{port}/v1/models", timeout=1.5) as r:
            return r.status == 200 and b"data" in r.read(4096)
    except Exception:
        return False


def main() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

    # Ports must be chosen before importing study.main because runtime reads
    # them at import time.
    external_llm = bool(os.environ.get("STUDY_LLM_BASE_URL"))
    requested_app = int(os.environ.get("STUDY_PORT", "8765"))
    llm_port = int(os.environ.get("STUDY_LLM_PORT", "8766"))
    if not external_llm:
        # Reuse an existing 随堂记 llama-server left by an earlier run. If some
        # unrelated service owns the port, choose a free one for our child.
        if not _port_free(llm_port) and not _llm_answers(llm_port):
            llm_port = _find_port(llm_port + 1, skip={requested_app})
    if requested_app == llm_port or not _port_free(requested_app):
        # Keep the app and model ports apart (also when a second instance opens).
        app_port = _find_port(requested_app + 1, skip={llm_port})
    else:
        app_port = requested_app
    os.environ["STUDY_PORT"] = str(app_port)
    os.environ["STUDY_LLM_PORT"] = str(llm_port)
    os.environ["STUDY_APP_URL"] = f"http://127.0.0.1:{app_port}"
    os.environ.setdefault("NO_PROXY", "127.0.0.1,localhost,::1")

    from study import config

    config.ensure_dirs()
    log_format = "%(asctime)s %(levelname)s %(name)s: %(message)s"
    handlers: list[logging.Handler] = [logging.StreamHandler(sys.stdout)]
    try:
        handlers.append(
            logging.FileHandler(config.LOG_DIR / "app.log", encoding="utf-8")
        )
    except Exception:
        pass
    logging.basicConfig(level=logging.INFO, format=log_format, handlers=handlers)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    log = logging.getLogger("study.run")

    import uvicorn
    from study.main import app

    url = f"http://127.0.0.1:{app_port}"
    print("", flush=True)
    print("  ┌──────────────────────────────────────────────┐", flush=True)
    print("  │  随堂记 · 本地实时学习文档                   │", flush=True)
    print("  ├──────────────────────────────────────────────┤", flush=True)
    print(f"  │  {url:<41} │", flush=True)
    print("  │  全部转写与整理都在本机完成                   │", flush=True)
    print("  │  关闭本窗口或按 Ctrl+C 即可结束                │", flush=True)
    print("  └──────────────────────────────────────────────┘", flush=True)
    print("", flush=True)
    log.info("starting app at %s (llm port %s)", url, llm_port)

    if os.environ.get("STUDY_NO_BROWSER") != "1":
        def _open() -> None:
            for _ in range(60):
                try:
                    with socket.create_connection(("127.0.0.1", app_port), timeout=0.4):
                        break
                except OSError:
                    time.sleep(0.25)
            try:
                webbrowser.open(url)
            except Exception:
                log.exception("could not open browser")

        threading.Thread(target=_open, name="open-browser", daemon=True).start()

    uvicorn.run(
        app,
        host="127.0.0.1",
        port=app_port,
        log_level="warning",
        access_log=False,
    )


if __name__ == "__main__":
    main()
