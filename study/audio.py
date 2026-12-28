from __future__ import annotations

import math
import os
import queue
import threading
import time
from pathlib import Path
from typing import Any, Iterator

import numpy as np


SAMPLE_RATE = 16000
FRAME_MS = 20
FRAME_SAMPLES = SAMPLE_RATE * FRAME_MS // 1000
START_RMS = float(os.environ.get("STUDY_START_RMS", "0.0040"))
STOP_RMS = float(os.environ.get("STUDY_STOP_RMS", "0.0018"))


class AudioError(RuntimeError):
    pass


class _StreamResampler:
    """Convert arbitrary input frames to 16 kHz mono float32."""

    def __init__(self, source_rate: int, channels: int) -> None:
        import av
        from av.audio.resampler import AudioResampler

        self._av = av
        self.source_rate = int(source_rate)
        self.channels = int(channels)
        self._resampler = AudioResampler(format="fltp", layout="mono", rate=SAMPLE_RATE)
        self._closed = False

    def _to_numpy(self, frames: list[Any]) -> np.ndarray:
        parts = [f.to_ndarray().reshape(-1) for f in frames]
        return np.concatenate(parts).astype(np.float32, copy=False) if parts else np.zeros(0, dtype=np.float32)

    def push_interleaved(self, mono: np.ndarray) -> np.ndarray:
        """Feed an already down-mixed native-rate block."""
        if self._closed or mono.size == 0:
            return np.zeros(0, dtype=np.float32)
        mono = np.ascontiguousarray(mono.astype(np.float32, copy=False).reshape(1, -1))
        frame = self._av.AudioFrame.from_ndarray(mono, format="flt", layout="mono")
        frame.sample_rate = self.source_rate
        return self._to_numpy(self._resampler.resample(frame))

    def push_av_frame(self, frame: Any) -> np.ndarray:
        if self._closed:
            return np.zeros(0, dtype=np.float32)
        return self._to_numpy(self._resampler.resample(frame))

    def flush(self) -> np.ndarray:
        if self._closed:
            return np.zeros(0, dtype=np.float32)
        self._closed = True
        return self._to_numpy(self._resampler.resample(None))


def _rms(x: np.ndarray) -> float:
    if x.size == 0:
        return 0.0
    return float(np.sqrt(np.mean(np.square(x, dtype=np.float64))))


def list_loopback_devices() -> dict[str, Any]:
    """Return the Windows WASAPI loopback output devices."""
    try:
        import pyaudiowpatch as pyaudio

        pa = pyaudio.PyAudio()
        try:
            default_index = None
            try:
                default_index = int(pa.get_default_wasapi_loopback().get("index"))
            except Exception:
                pass
            found: list[dict[str, Any]] = []
            for i in range(pa.get_device_count()):
                try:
                    d = pa.get_device_info_by_index(i)
                except Exception:
                    continue
                if not d.get("isLoopbackDevice") or int(d.get("maxInputChannels") or 0) <= 0:
                    continue
                name = str(d.get("name") or f"播放设备 {i}")
                found.append(
                    {
                        "index": int(i),
                        "name": name,
                        "display_name": name.replace(" [Loopback]", ""),
                        "rate": int(round(float(d.get("defaultSampleRate") or 48000))),
                        "channels": int(d.get("maxInputChannels") or 2),
                        "is_default": int(i) == default_index,
                    }
                )
            found.sort(key=lambda d: (not d["is_default"], d["index"]))
            return {"devices": found, "error": None}
        finally:
            pa.terminate()
    except Exception as exc:
        return {"devices": [], "error": f"{type(exc).__name__}: {exc}"}


def capture_loopback(device_index: int, stop_event: threading.Event) -> Iterator[np.ndarray]:
    """Yield 16 kHz mono float32 audio from one WASAPI loopback device."""
    try:
        import pyaudiowpatch as pyaudio
    except Exception as exc:
        raise AudioError(f"无法加载 pyaudiowpatch: {exc}") from exc

    pa = pyaudio.PyAudio()
    stream = None
    try:
        try:
            dev = pa.get_device_info_by_index(int(device_index))
        except Exception as exc:
            raise AudioError("找不到所选的系统播放设备，请刷新设备列表后再试。") from exc
        if not dev.get("isLoopbackDevice"):
            raise AudioError("所选设备不是系统声音回环设备。")
        rate = int(round(float(dev.get("defaultSampleRate") or 48000)))
        channels = max(1, int(dev.get("maxInputChannels") or 2))
        # 50 ms blocks keep Stop responsive and the pipeline latency low.
        block_frames = max(256, int(rate * 0.05))
        audio_queue: queue.Queue[bytes] = queue.Queue(maxsize=200)

        def stream_callback(in_data, frame_count, time_info, status):
            if in_data:
                try:
                    audio_queue.put_nowait(in_data)
                except queue.Full:
                    # If the consumer ever falls this far behind, drop the
                    # oldest block rather than blocking PortAudio's thread.
                    try:
                        audio_queue.get_nowait()
                        audio_queue.put_nowait(in_data)
                    except Exception:
                        pass
            return (None, pyaudio.paContinue)

        try:
            stream = pa.open(
                format=pyaudio.paFloat32,
                channels=channels,
                rate=rate,
                input=True,
                input_device_index=int(device_index),
                frames_per_buffer=block_frames,
                stream_callback=stream_callback,
                start=False,
            )
        except Exception as exc:
            raise AudioError(
                f"无法打开系统声音设备：{exc}。请确认视频正在使用这个播放设备，或换一个设备再试。"
            ) from exc

        resampler = _StreamResampler(rate, channels)
        stream.start_stream()
        while not stop_event.is_set():
            try:
                raw = audio_queue.get(timeout=0.1)
            except queue.Empty:
                continue
            data = np.frombuffer(raw, dtype=np.float32)
            if channels > 1:
                data = data.reshape(-1, channels).mean(axis=1, dtype=np.float32)
            out = resampler.push_interleaved(data)
            if out.size:
                yield out
        tail = resampler.flush()
        if tail.size and not stop_event.is_set():
            yield tail
    finally:
        try:
            if stream is not None:
                stream.stop_stream()
                stream.close()
        except Exception:
            pass
        try:
            pa.terminate()
        except Exception:
            pass


def decode_file_audio(path: str | os.PathLike[str]) -> Iterator[np.ndarray]:
    """Decode any audio/video file supported by FFmpeg (through PyAV) to 16k mono."""
    import av

    container = None
    try:
        container = av.open(str(path))
        if not container.streams.audio:
            raise AudioError("这个文件里没有可读取的音轨。")
        stream = container.streams.audio[0]
        resampler = _StreamResampler(
            int(stream.codec_context.sample_rate or 48000),
            int(stream.codec_context.channels or 1),
        )
        for frame in container.decode(stream):
            out = resampler.push_av_frame(frame)
            if out.size:
                yield out
        tail = resampler.flush()
        if tail.size:
            yield tail
    except AudioError:
        raise
    except Exception as exc:
        raise AudioError(f"无法解码这个文件：{exc}") from exc
    finally:
        try:
            if container is not None:
                container.close()
        except Exception:
            pass


def file_has_audio(path: str | os.PathLike[str]) -> tuple[bool, str | None]:
    try:
        import av

        with av.open(str(path)) as container:
            if not container.streams.audio:
                return False, "文件里没有音轨。"
        return True, None
    except Exception as exc:
        return False, f"不是可读取的音频/视频文件：{exc}"
