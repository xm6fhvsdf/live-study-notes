from __future__ import annotations

import json
import os
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def _env_path(name: str, default: Path) -> Path:
    raw = os.environ.get(name)
    return Path(raw).expanduser().resolve() if raw else default


DATA_DIR = _env_path("STUDY_DATA_DIR", ROOT / "data")
SESSION_DIR = DATA_DIR / "sessions"
UPLOAD_DIR = DATA_DIR / "uploads"
LOG_DIR = DATA_DIR / "logs"
DEMO_DIR = DATA_DIR / "demo"

MODELS_DIR = ROOT / "models"
WHISPER_DIR = _env_path("STUDY_WHISPER_DIR", MODELS_DIR / "whisper-large-v3-turbo")
QWEN_MODEL = _env_path(
    "STUDY_QWEN_MODEL", MODELS_DIR / "Qwen3-4B-Instruct-2507-Q4_K_M.gguf"
)
VENDOR_LLAMA_DIR = ROOT / "vendor" / "llama.cpp"
VENDOR_CUDA_DIR = ROOT / "vendor" / "cuda"

STATIC_DIR = ROOT / "static"
INDEX_TEMPLATE = STATIC_DIR / "index.html"

HOST = "127.0.0.1"
APP_PORT = int(os.environ.get("STUDY_PORT", "8765"))
LLM_PORT = int(os.environ.get("STUDY_LLM_PORT", "8766"))
LLM_CONTEXT = int(os.environ.get("STUDY_LLM_CONTEXT", "8192"))
LLM_BASE_URL = os.environ.get("STUDY_LLM_BASE_URL", "").rstrip("/")

ASR_DEVICE = os.environ.get("STUDY_ASR_DEVICE", "cuda").strip().lower() or "cuda"
ASR_COMPUTE = os.environ.get("STUDY_ASR_COMPUTE", "int8_float16").strip() or "int8_float16"
ASR_CPU_COMPUTE = os.environ.get("STUDY_ASR_CPU_COMPUTE", "int8").strip() or "int8"

FILE_SPEED_DEFAULT = float(os.environ.get("STUDY_FILE_SPEED", "1.0"))
FILE_SPEED_TEST = float(os.environ.get("STUDY_FILE_SPEED_TEST", "1.0"))

WHISPER_DISPLAY_NAME = "Whisper large-v3-turbo"
LLM_DISPLAY_NAME = "Qwen3-4B-Instruct-2507"
MODEL_DISPLAY_NAME = "Qwen3-4B-Instruct-2507 · Q4_K_M"

SESSION_ACTIVE_STATUSES = {"starting", "waiting", "live", "finalizing"}
SESSION_STATUSES = SESSION_ACTIVE_STATUSES | {"done", "error", "interrupted"}

_DLL_HANDLES: list[object] = []
_DLL_PATHS_READY = False


def ensure_dirs() -> None:
    for p in (DATA_DIR, SESSION_DIR, UPLOAD_DIR, LOG_DIR, DEMO_DIR):
        p.mkdir(parents=True, exist_ok=True)


def llama_server_exe() -> Path | None:
    """Find the server next to llama.cpp's CUDA DLLs."""
    if not VENDOR_LLAMA_DIR.exists():
        return None
    marker = VENDOR_LLAMA_DIR / ".ready.json"
    if marker.exists():
        try:
            rel = json.loads(marker.read_text(encoding="utf-8")).get("server")
            if rel:
                path = (ROOT / rel).resolve()
                if path.is_file():
                    return path
        except Exception:
            pass
    found = next(VENDOR_LLAMA_DIR.rglob("llama-server.exe"), None)
    return found.resolve() if found else None


def llama_work_dir() -> Path | None:
    exe = llama_server_exe()
    return exe.parent if exe else None


def prepare_cuda_dll_paths() -> list[str]:
    """Make pip-installed CUDA DLLs discoverable before importing CTranslate2.

    CTranslate2 on Windows needs cuBLAS 12, cuDNN 9 and the CUDA runtime. They
    are installed from PyPI into site-packages/nvidia/*/bin.
    """
    global _DLL_PATHS_READY
    if _DLL_PATHS_READY or sys.platform != "win32":
        return []
    _DLL_PATHS_READY = True
    found: list[str] = []
    try:
        import site

        roots = []
        for value in list(site.getsitepackages()) + [site.getusersitepackages()]:
            p = Path(value) / "nvidia"
            if p.exists():
                roots.append(p)
        for site_value in sys.path:
            p = Path(site_value) / "nvidia"
            if p.exists() and p not in roots:
                roots.append(p)

        for root in roots:
            for dll_dir in sorted(root.glob("*/bin")):
                if not dll_dir.is_dir():
                    continue
                if any(dll_dir.glob("*.dll")):
                    try:
                        _DLL_HANDLES.append(os.add_dll_directory(str(dll_dir)))
                    except OSError:
                        pass
                    found.append(str(dll_dir))
                    current = os.environ.get("PATH", "")
                    if str(dll_dir) not in current.split(os.pathsep):
                        os.environ["PATH"] = str(dll_dir) + os.pathsep + current
        # cuBLAS / cuDNN / CUDA runtime archives downloaded from NVIDIA's
        # redistributable index live here instead of in site-packages.
        if VENDOR_CUDA_DIR.exists():
            for dll_dir in sorted(VENDOR_CUDA_DIR.rglob("bin")):
                if not dll_dir.is_dir() or not any(dll_dir.glob("*.dll")):
                    continue
                if str(dll_dir) in found:
                    continue
                try:
                    _DLL_HANDLES.append(os.add_dll_directory(str(dll_dir)))
                except OSError:
                    pass
                found.append(str(dll_dir))
                current = os.environ.get("PATH", "")
                if str(dll_dir) not in current.split(os.pathsep):
                    os.environ["PATH"] = str(dll_dir) + os.pathsep + current
        if found:
            # Some CUDA components still look next to the process executable.
            # Adding every DLL directory to PATH covers both loader strategies.
            os.environ["STUDY_CUDA_DLL_DIRS"] = os.pathsep.join(found)
    except Exception:
        pass
    return found


def llm_context_size() -> int:
    return max(4096, min(int(LLM_CONTEXT), 16384))
