#!/usr/bin/env python3
"""Download the local-only models used by 随堂记.

Everything is downloaded over HTTPS into this project:

* Whisper large-v3-turbo (CTranslate2)  -> models/whisper-large-v3-turbo
* Qwen3-4B-Instruct-2507, Q4_K_M GGUF   -> models/Qwen3-4B-Instruct-2507-Q4_K_M.gguf
* llama.cpp Windows CUDA 12.4 server    -> vendor/llama.cpp

The default model hosts are mirrors that are reachable from mainland China.
Override them with HF_ENDPOINT / LLAMA_TAG if you prefer different ones.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import shutil
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
MODELS = ROOT / "models"
WHISPER_DIR = MODELS / "whisper-large-v3-turbo"
VENDOR_LLAMA = ROOT / "vendor" / "llama.cpp"
VENDOR_CUDA = ROOT / "vendor" / "cuda"
CACHE = ROOT / ".cache" / "downloads"

WHISPER_REPO = "mobiuslabsgmbh/faster-whisper-large-v3-turbo"
WHISPER_FILES = [
    "config.json",
    "model.bin",
    "preprocessor_config.json",
    "tokenizer.json",
    "vocabulary.json",
]
QWEN_REPO = "unsloth/Qwen3-4B-Instruct-2507-GGUF"
QWEN_FILE = "Qwen3-4B-Instruct-2507-Q4_K_M.gguf"
LLAMA_REPO = "ggml-org/llama.cpp"
DEFAULT_LLAMA_TAG = "b13741"
DEFAULT_GITHUB_MIRROR = os.environ.get("GITHUB_MIRROR", "https://gh-proxy.com/")

# NVIDIA's public redistributable index. These are the runtime DLLs
# CTranslate2 needs; there is no nvidia-cublas-cu12 wheel for Windows.
CUDA_REDIST = "https://developer.download.nvidia.com/compute"
CUDA_LIBS = {
    "cublas": {
        "url": f"{CUDA_REDIST}/cuda/redist/libcublas/windows-x86_64/libcublas-windows-x86_64-12.4.5.8-archive.zip",
        "size": 391538487,
        "sha256": "698140f12da055a3709eee2e022fcfe7bc8edf31f30115e3f7a5c877a9491de5",
    },
    "cudart": {
        "url": f"{CUDA_REDIST}/cuda/redist/cuda_cudart/windows-x86_64/cuda_cudart-windows-x86_64-12.4.127-archive.zip",
        "size": 2474721,
        "sha256": "6a1c32e68ee1a95ca17334691ff9ad1ffe7f352c24a083d55e4c96b8063b2bcb",
    },
    "cudnn": {
        "url": f"{CUDA_REDIST}/cudnn/redist/cudnn/windows-x86_64/cudnn-windows-x86_64-9.10.2.21_cuda12-archive.zip",
        "size": 683336095,
        "sha256": "c1a4567d822ebda7373fa1f19255dff4942302de741f830160b6c7d1fb31af23",
    },
}

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) LiveStudySetup/1.0"
CHUNK = 32 * 1024 * 1024


def opener() -> urllib.request.OpenerDirector:
    # Bypass the Windows registry proxy. A stale 127.0.0.1 proxy is a very
    # common reason local setup scripts fail while browsers still work.
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def get_json(url: str, timeout: int = 40) -> dict:
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    with opener().open(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def fmt_bytes(n: float) -> str:
    return f"{n / 1_000_000:.1f} MB"


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while True:
            block = f.read(8 * 1024 * 1024)
            if not block:
                break
            h.update(block)
    return h.hexdigest()


class Progress:
    def __init__(self, label: str, total: int) -> None:
        self.label = label
        self.total = total
        self.done = 0
        self.started = time.monotonic()
        self._last_print = 0.0
        self._lock = threading.Lock()

    def add(self, n: int) -> None:
        with self._lock:
            self.done += n
            now = time.monotonic()
            if now - self._last_print >= 5 or self.done >= self.total:
                self._last_print = now
                speed = self.done / max(0.1, now - self.started) / 1_000_000
                pct = 100 * self.done / self.total if self.total else 0
                print(
                    f"  {self.label}: {pct:5.1f}%  "
                    f"{self.done / 1_000_000:,.0f}/{self.total / 1_000_000:,.0f} MB  "
                    f"{speed:.1f} MB/s",
                    flush=True,
                )


def _range_download(
    url: str,
    part: Path,
    total: int,
    label: str,
    workers: int = 4,
) -> None:
    """Download a URL with a handful of parallel Range requests."""
    tasks = [(s, min(s + CHUNK, total) - 1) for s in range(0, total, CHUNK)]
    progress = Progress(label, total)

    def fetch_range(start: int, end: int) -> int:
        last_err: Exception | None = None
        for attempt in range(4):
            try:
                req = urllib.request.Request(
                    url,
                    headers={
                        "User-Agent": UA,
                        "Range": f"bytes={start}-{end}",
                        "Accept-Encoding": "identity",
                    },
                )
                want = end - start + 1
                got = 0
                with opener().open(req, timeout=90) as r:
                    if r.status != 206:
                        raise RuntimeError(f"server ignored Range (HTTP {r.status})")
                    with part.open("r+b") as f:
                        f.seek(start)
                        while got < want:
                            block = r.read(min(1024 * 1024, want - got))
                            if not block:
                                break
                            f.write(block)
                            got += len(block)
                if got != want:
                    raise IOError(f"short range read {got}/{want} for bytes {start}-{end}")
                progress.add(got)
                return got
            except Exception as exc:  # retry transient CDN resets
                last_err = exc
                time.sleep(1.5 * (attempt + 1))
        raise RuntimeError(f"range {start}-{end} failed: {last_err}")

    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        futures = [pool.submit(fetch_range, s, e) for s, e in tasks]
        for fut in as_completed(futures):
            fut.result()


def _single_download(url: str, part: Path, total: int | None, label: str) -> None:
    progress = Progress(label, total or 1)
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Encoding": "identity"})
    with opener().open(req, timeout=90) as r, part.open("wb") as f:
        size = int(r.headers.get("Content-Length") or 0) or total
        progress.total = size or 1
        while True:
            block = r.read(1024 * 1024)
            if not block:
                break
            f.write(block)
            progress.add(len(block))


def download(
    url: str,
    dest: Path,
    *,
    expected_size: int | None = None,
    sha256: str | None = None,
    label: str | None = None,
    workers: int = 4,
) -> None:
    label = label or dest.name
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists():
        if expected_size is None or dest.stat().st_size == expected_size:
            if sha256:
                print(f"  checking {label} ...", flush=True)
                if sha256_file(dest).lower() == sha256.lower():
                    print(f"  ✓ {label} already complete", flush=True)
                    return
                print(f"  ! {label} checksum mismatch, downloading again", flush=True)
            else:
                print(f"  ✓ {label} already present ({fmt_bytes(dest.stat().st_size)})", flush=True)
                return
        dest.unlink()

    part = dest.with_name(dest.name + ".part")

    # Probe whether the host supports byte ranges (HF mirror and GitHub do).
    total = expected_size
    range_ok = False
    try:
        probe = urllib.request.Request(
            url,
            headers={"User-Agent": UA, "Range": "bytes=0-0", "Accept-Encoding": "identity"},
        )
        with opener().open(probe, timeout=45) as r:
            if r.status == 206:
                cr = r.headers.get("Content-Range", "")
                m = re.search(r"/(\d+)$", cr)
                if m:
                    total = int(m.group(1))
                    range_ok = True
            elif not total:
                cl = r.headers.get("Content-Length")
                total = int(cl) if cl else None
    except Exception as exc:
        if total is None:
            raise RuntimeError(f"cannot reach {url}: {exc}") from exc

    print(f"\n→ {label}  ({fmt_bytes(total) if total else 'size unknown'})", flush=True)
    try:
        if range_ok and total and workers > 1:
            with part.open("wb") as f:
                f.truncate(total)
            _range_download(url, part, total, label, workers=workers)
        else:
            _single_download(url, part, total, label)
    except Exception:
        # Leave the .part file only when it may still be useful to a human.
        raise

    actual = part.stat().st_size
    if total and actual != total:
        raise RuntimeError(f"{label}: size mismatch ({actual} != {total})")
    if sha256:
        print(f"  verifying sha256 for {label} ...", flush=True)
        actual_hash = sha256_file(part)
        if actual_hash.lower() != sha256.lower():
            raise RuntimeError(f"{label}: sha256 mismatch")
        print("  ✓ checksum ok", flush=True)
    os.replace(part, dest)
    print(f"✓ saved {dest.relative_to(ROOT)}", flush=True)


def hf_siblings(repo: str, mirror: str) -> dict[str, dict]:
    url = f"{mirror}/api/models/{urllib.parse.quote(repo, safe='/')}?blobs=true"
    data = get_json(url)
    return {s.get("rfilename"): s for s in data.get("siblings", []) if s.get("rfilename")}


def ensure_whisper(mirror: str, workers: int) -> None:
    print("\n=== Whisper large-v3-turbo (本地语音转写) ===", flush=True)
    info = hf_siblings(WHISPER_REPO, mirror)
    for name in WHISPER_FILES:
        meta = info.get(name)
        if not meta:
            raise RuntimeError(f"{name} not found in {WHISPER_REPO}")
        size = meta.get("size") or (meta.get("lfs") or {}).get("size")
        sha = (meta.get("lfs") or {}).get("sha256")
        url = f"{mirror}/{WHISPER_REPO}/resolve/main/{urllib.parse.quote(name)}"
        download(
            url,
            WHISPER_DIR / name,
            expected_size=int(size) if size else None,
            sha256=sha,
            label=f"whisper/{name}",
            workers=workers,
        )
    (WHISPER_DIR / ".ready").write_text("faster-whisper large-v3-turbo\n", encoding="utf-8")


def ensure_qwen(mirror: str, workers: int) -> None:
    print("\n=== Qwen3-4B-Instruct-2507 GGUF (本地整理模型) ===", flush=True)
    info = hf_siblings(QWEN_REPO, mirror)
    meta = info.get(QWEN_FILE)
    if not meta:
        raise RuntimeError(f"{QWEN_FILE} not found in {QWEN_REPO}")
    size = meta.get("size") or (meta.get("lfs") or {}).get("size")
    sha = (meta.get("lfs") or {}).get("sha256")
    url = f"{mirror}/{QWEN_REPO}/resolve/main/{urllib.parse.quote(QWEN_FILE)}"
    download(
        url,
        MODELS / QWEN_FILE,
        expected_size=int(size) if size else None,
        sha256=sha,
        label=QWEN_FILE,
        workers=workers,
    )


def ensure_llama(tag: str, workers: int, github_mirror: str = DEFAULT_GITHUB_MIRROR) -> None:
    print(f"\n=== llama.cpp {tag} Windows CUDA 12.4 (本地推理服务) ===", flush=True)
    release = get_json(f"https://api.github.com/repos/{LLAMA_REPO}/releases/tags/{tag}")
    assets = {a["name"]: a for a in release.get("assets", [])}
    wanted = [
        f"llama-{tag}-bin-win-cuda-12.4-x64.zip",
        "cudart-llama-bin-win-cuda-12.4-x64.zip",
    ]
    for name in wanted:
        if name not in assets:
            near = [n for n in assets if "win" in n and ("cuda-12.4" in n or "cudart" in n)]
            raise RuntimeError(f"release asset {name} missing; candidates: {near[:8]}")

    VENDOR_LLAMA.mkdir(parents=True, exist_ok=True)
    for name in wanted:
        a = assets[name]
        dest = CACHE / name
        digest = (a.get("digest") or "").removeprefix("sha256:") or None
        original_url = a["browser_download_url"]
        prefix = (github_mirror or "").rstrip("/")
        url = f"{prefix}/{original_url}" if prefix else original_url
        download(
            url,
            dest,
            expected_size=int(a.get("size") or 0) or None,
            sha256=digest,
            label=name,
            workers=workers,
        )
        print(f"  extracting {name} ...", flush=True)
        with zipfile.ZipFile(dest) as zf:
            bad = [n for n in zf.namelist() if Path(n).is_absolute() or ".." in Path(n).parts]
            if bad:
                raise RuntimeError(f"unsafe zip member: {bad[:3]}")
            zf.extractall(VENDOR_LLAMA)

    exe = next(VENDOR_LLAMA.rglob("llama-server.exe"), None)
    if exe is None:
        raise RuntimeError("llama-server.exe was not found after extraction")
    marker = {
        "tag": tag,
        "server": str(exe.relative_to(ROOT)),
        "installed_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    (VENDOR_LLAMA / ".ready.json").write_text(json.dumps(marker, indent=2), encoding="utf-8")
    print(f"✓ llama-server: {exe.relative_to(ROOT)}", flush=True)


def ensure_cuda_libs(workers: int) -> None:
    print("\n=== CUDA 12.4 runtime / cuBLAS / cuDNN 9 (Whisper GPU 加速) ===", flush=True)
    for name, meta in CUDA_LIBS.items():
        zip_path = CACHE / f"cuda-{name}-{meta['size']}.zip"
        download(
            meta["url"],
            zip_path,
            expected_size=meta["size"],
            sha256=meta["sha256"],
            label=f"NVIDIA {name}",
            workers=workers,
        )
        dest = VENDOR_CUDA / name
        dest.mkdir(parents=True, exist_ok=True)
        print(f"  extracting NVIDIA {name} ...", flush=True)
        with zipfile.ZipFile(zip_path) as zf:
            bad = [n for n in zf.namelist() if Path(n).is_absolute() or ".." in Path(n).parts]
            if bad:
                raise RuntimeError(f"unsafe zip member: {bad[:3]}")
            zf.extractall(dest)
        dlls = list(dest.rglob("*.dll"))
        print(f"  ✓ {len(dlls)} DLLs", flush=True)
    (VENDOR_CUDA / ".ready.json").write_text(
        json.dumps({"installed_at": time.strftime("%Y-%m-%d %H:%M:%S")}, indent=2),
        encoding="utf-8",
    )
    print(f"✓ CUDA libraries: {VENDOR_CUDA.relative_to(ROOT)}", flush=True)


def disk_free_gb(path: Path) -> float:
    usage = shutil.disk_usage(path)
    return usage.free / (1024**3)


def main() -> int:
    # The Windows console may default to GBK. Keep progress output valid even
    # when it is redirected to a log file.
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    parser = argparse.ArgumentParser(description="Download the local models for 随堂记")
    parser.add_argument("--mirror", default=os.environ.get("HF_ENDPOINT", "https://hf-mirror.com"))
    parser.add_argument("--tag", default=os.environ.get("LLAMA_TAG", DEFAULT_LLAMA_TAG))
    parser.add_argument(
        "--github-mirror",
        default=DEFAULT_GITHUB_MIRROR,
        help="Prefix for GitHub release downloads; set empty for direct GitHub (e.g. https://gh-proxy.com/)",
    )
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--skip-whisper", action="store_true")
    parser.add_argument("--skip-qwen", action="store_true")
    parser.add_argument("--skip-llama", action="store_true")
    parser.add_argument("--skip-cuda", action="store_true")
    args = parser.parse_args()

    ROOT.mkdir(exist_ok=True)
    print("随堂记 · 本地模型安装器")
    print(f"项目目录: {ROOT}")
    print(f"Hugging Face 镜像: {args.mirror}")
    print(f"可用磁盘: {disk_free_gb(ROOT):.1f} GB")
    if disk_free_gb(ROOT) < 9:
        print("警告: 建议至少预留 9 GB 磁盘空间。", file=sys.stderr)
    started = time.monotonic()
    try:
        if not args.skip_whisper:
            ensure_whisper(args.mirror.rstrip("/"), args.workers)
        if not args.skip_qwen:
            ensure_qwen(args.mirror.rstrip("/"), args.workers)
        if not args.skip_cuda:
            ensure_cuda_libs(args.workers)
        if not args.skip_llama:
            ensure_llama(args.tag, args.workers, args.github_mirror)
    except Exception as exc:
        print(f"\n✗ 下载失败: {exc}", file=sys.stderr)
        print("可以重新运行本脚本，已完成的文件会跳过。", file=sys.stderr)
        return 1
    print(f"\n全部完成，用时 {(time.monotonic() - started) / 60:.1f} 分钟。", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
