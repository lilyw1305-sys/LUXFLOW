from __future__ import annotations

import json
import math
import queue
import re
import shutil
import subprocess
import threading
from collections import Counter, deque
from collections.abc import Callable, Iterable, Mapping
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from time import monotonic
from typing import TYPE_CHECKING

import numpy as np

from .models import CancelledError

if TYPE_CHECKING:
    from .models import Asset


_PROTOCOLS = "file,pipe,crypto,data"
_NEW_PROCESS_FLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_V_TIME_BASE = re.compile(rb"config in time_base:\s*(\d+)/(\d+)")
_V_FRAME = re.compile(rb"\bn:\s*\d+\s+pts:\s*(-?\d+)\b")
_END = object()
_SEEK_PREROLL_US = 750_000
_MAX_DECODERS = 16
_FRAME_BUFFER_BUDGET = 128 * 1024 * 1024
_PREFETCH_FRAMES = 3
_DECODE_EDGE = 960

_VideoFrame = tuple[int, np.ndarray]


class VideoError(ValueError):
    pass


class VideoCancelled(CancelledError):
    pass


def _executable(name: str) -> str:
    if executable := shutil.which(name):
        return executable
    raise VideoError(f"找不到 {name}，请安装 FFmpeg 并将其 bin 目录加入 PATH。")


def _resolve(path: str | Path | None) -> Path:
    if path is None:
        raise VideoError("视频素材没有可读取的本地文件")
    resolved = Path(path).resolve()
    if not resolved.is_file():
        raise VideoError(f"找不到视频文件：{resolved.name}")
    return resolved


def _seconds(value: object) -> float | None:
    try:
        seconds = float(value)
    except (ValueError, TypeError):
        return None
    return seconds if math.isfinite(seconds) else None


@dataclass(frozen=True)
class _Media:
    path: Path
    width: int
    height: int
    duration_ms: int
    start_us: int

    @property
    def decode_size(self) -> tuple[int, int]:
        shrink = min(1, _DECODE_EDGE / max(self.width, self.height))
        return max(1, round(self.width * shrink)), max(1, round(self.height * shrink))

    @property
    def buffer_bytes(self) -> int:
        # Current and following frames, the prefetch queue and one pending producer frame.
        return math.prod(self.decode_size) * 3 * (_PREFETCH_FRAMES + 3)


def _probe(path: str | Path | None, cancelled: Callable[[], bool] | None = None) -> _Media:
    path = _resolve(path)
    args = [
        _executable("ffprobe"), "-v", "error", "-protocol_whitelist", _PROTOCOLS,
        "-select_streams", "V:0", "-show_entries",
        "stream=width,height,sample_aspect_ratio,start_time,duration:stream_side_data=rotation:"
        "stream_tags=rotate:format=format_name,start_time,duration",
        "-of", "json", str(path),
    ]
    try:
        output = _probe_output(args, cancelled)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise VideoError(f"读取视频信息失败：{path.name}（{error}）") from error
    if output.returncode:
        detail = output.stderr.decode("utf-8", errors="replace").strip()
        raise VideoError(f"无法读取视频：{path.name}\n{detail}")
    try:
        data = json.loads(output.stdout)
        stream = data["streams"][0]
        width, height = int(stream["width"]), int(stream["height"])
    except (ValueError, TypeError, KeyError, IndexError) as error:
        raise VideoError(f"文件中没有可读取的视频轨道：{path.name}") from error
    if width <= 0 or height <= 0:
        raise VideoError(f"视频尺寸无效：{path.name}")

    try:
        numerator, denominator = map(int, stream.get("sample_aspect_ratio", "1:1").split(":"))
        if 0 < numerator <= denominator * 16 and 0 < denominator <= numerator * 16:
            width = max(1, round(width * numerator / denominator))
    except ValueError:
        pass
    rotation = next(
        (side["rotation"] for side in stream.get("side_data_list", ()) if "rotation" in side),
        stream.get("tags", {}).get("rotate", 0),
    )
    if math.isclose((_seconds(rotation) or 0) % 180, 90, abs_tol=0.01):
        width, height = height, width

    container = data.get("format", {})
    start = _seconds(stream.get("start_time"))
    if start is None:
        start = _seconds(container.get("start_time")) or 0
    duration = _seconds(stream.get("duration"))
    if duration is None:
        duration = _seconds(container.get("duration"))
        if duration is not None and "matroska" in container.get("format_name", "") and 0 < start < duration:
            # A Matroska segment duration includes any blank time before the selected stream starts.
            duration -= start
    if duration is None or duration <= 0:
        raise VideoError(f"无法确定视频时长：{path.name}")
    return _Media(path, width, height, max(1, math.ceil(duration * 1000)), round(start * 1_000_000))


def _probe_output(args: list[str], cancelled: Callable[[], bool] | None) -> subprocess.CompletedProcess:
    if cancelled is None:
        return subprocess.run(args, capture_output=True, timeout=30, creationflags=_NEW_PROCESS_FLAGS)
    with subprocess.Popen(
        args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL,
        creationflags=_NEW_PROCESS_FLAGS,
    ) as process:
        deadline = monotonic() + 30
        try:
            while True:
                if cancelled():
                    raise VideoCancelled("已取消读取视频")
                remaining = deadline - monotonic()
                if remaining <= 0:
                    raise subprocess.TimeoutExpired(args, 30)
                try:
                    stdout, stderr = process.communicate(timeout=min(0.1, remaining))
                except subprocess.TimeoutExpired:
                    continue
                return subprocess.CompletedProcess(args, process.returncode, stdout, stderr)
        finally:
            if process.poll() is None:
                process.kill()
                process.communicate()


def probe_video(path: str | Path) -> dict[str, int]:
    media = _probe(path)
    return {"duration_ms": media.duration_ms, "width": media.width, "height": media.height}


class _Decoder:
    def __init__(self, media: _Media, start_us: int | None, cancelled: Callable[[], bool]):
        width, height = media.decode_size
        self._shape = (height, width, 3)
        self._name = media.path.name
        self._cancelled = cancelled
        self._closed = threading.Event()
        self._timestamps: queue.SimpleQueue = queue.SimpleQueue()
        self._frames: queue.Queue = queue.Queue(maxsize=_PREFETCH_FRAMES)
        self._diagnostics: deque[bytes] = deque(maxlen=12)
        self._ended = False
        args = [
            _executable("ffmpeg"), "-hide_banner", "-nostats", "-nostdin", "-loglevel", "info", "-xerror",
            "-filter_threads", "1", "-fflags", "+genpts", "-threads", "2", "-protocol_whitelist", _PROTOCOLS,
        ]
        if start_us is not None:
            args += ["-seek_timestamp", "1", "-ss", f"{start_us / 1_000_000:.6f}"]
        args += [
            "-copyts", "-i", str(media.path), "-map", "0:V:0", "-an", "-sn", "-dn",
            "-vf", f"scale={width}:{height}:flags=bilinear,showinfo=checksum=0",
            "-pix_fmt", "rgb24", "-fps_mode", "passthrough", "-c:v", "rawvideo", "-threads:v", "1",
            "-f", "rawvideo", "pipe:1",
        ]
        try:
            self._process = subprocess.Popen(
                args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                creationflags=_NEW_PROCESS_FLAGS,
            )
        except OSError as error:
            raise VideoError(f"无法启动视频解码：{self._name}（{error}）") from error
        self._threads = [
            threading.Thread(target=self._read_timestamps, daemon=True, name="lux-video-timestamps"),
            threading.Thread(target=self._read_pixels, daemon=True, name="lux-video-pixels"),
        ]
        for thread in self._threads:
            thread.start()

    def _read_timestamps(self) -> None:
        numerator, denominator = 1, 1
        try:
            with self._process.stderr as stderr:
                for line in stderr:
                    if b"Parsed_showinfo" not in line:
                        self._diagnostics.append(line)
                        continue
                    if base := _V_TIME_BASE.search(line):
                        numerator, denominator = map(int, base.groups())
                    elif frame := _V_FRAME.search(line):
                        pts = int(frame[1]) * numerator * 1_000_000
                        self._timestamps.put((pts + denominator // 2) // denominator)
        finally:
            self._timestamps.put(_END)

    def _publish(self, item: object) -> bool:
        while not self._closed.is_set():
            try:
                self._frames.put(item, timeout=0.05)
                return True
            except queue.Full:
                continue
        return False

    def _read_pixels(self) -> None:
        frame_bytes = math.prod(self._shape)
        failure = None
        try:
            with self._process.stdout as stdout:
                while not self._closed.is_set():
                    pixels = stdout.read(frame_bytes)
                    if not pixels:
                        break
                    if len(pixels) != frame_bytes:
                        failure = "视频帧数据不完整"
                        break
                    time_us = self._timestamps.get()
                    if time_us is _END:
                        failure = "视频帧缺少时间戳"
                        break
                    frame = np.frombuffer(pixels, dtype=np.uint8).reshape(self._shape)
                    if not self._publish((time_us, frame)):
                        return
            if not self._closed.is_set() and self._process.wait() and failure is None:
                failure = "FFmpeg 解码失败"
        except OSError as error:
            failure = str(error)
        if failure:
            detail = b"".join(tuple(self._diagnostics)).decode("utf-8", errors="replace").strip()
            self._publish(VideoError(f"{failure}：{self._name}\n{detail}"))
        self._publish(_END)

    def next(self) -> _VideoFrame | None:
        while not self._ended:
            if self._closed.is_set() or self._cancelled():
                raise VideoCancelled("已取消视频解码")
            try:
                item = self._frames.get(timeout=0.05)
            except queue.Empty:
                continue
            if item is _END:
                self._ended = True
                return None
            if isinstance(item, Exception):
                raise item
            return item
        return None

    def close(self) -> None:
        self._closed.set()
        if self._process.poll() is None:
            with suppress(ProcessLookupError):
                self._process.terminate()
            try:
                self._process.wait(timeout=1)
            except subprocess.TimeoutExpired:
                with suppress(ProcessLookupError):
                    self._process.kill()
                self._process.wait()
        for thread in self._threads:
            thread.join(timeout=1)


class _Cursor:
    def __init__(self, asset_id: str, media: _Media, start_us: int | None, cancelled: Callable[[], bool]):
        self.asset_id = asset_id
        self.start_us = start_us
        self.decoder = _Decoder(media, start_us, cancelled)
        self.current: _VideoFrame | None = None
        try:
            self.following = self.decoder.next()
        except BaseException:
            self.decoder.close()
            raise

    def reuse_distance(self, target_us: int) -> int | None:
        if self.current is None:
            if self.start_us is None and self.following is not None and target_us < self.following[0]:
                return self.following[0] - target_us
            return None
        since_current = target_us - self.current[0]
        if since_current < 0:
            return None
        if self.following is None or target_us <= self.following[0] + _SEEK_PREROLL_US:
            return since_current
        return None

    def at(self, target_us: int) -> _VideoFrame | None:
        while self.following is not None and self.following[0] <= target_us:
            self.current, self.following = self.following, self.decoder.next()
        return self.current or self.following

    def close(self) -> None:
        self.decoder.close()


class VideoSource:
    """Decode original media on demand with PTS-based seeking and bounded prefetch."""

    def __init__(
        self, assets: Mapping[str, Asset] | Iterable[Asset],
        cancel: Callable[[], bool] | threading.Event | None = None,
    ):
        self._assets = dict(assets) if isinstance(assets, Mapping) else {asset.id: asset for asset in assets}
        self._media: dict[str, _Media] = {}
        self._cursors: list[_Cursor] = []
        self._active_counts: Counter[str] | None = None
        self._cancel = cancel
        self._closed = threading.Event()
        self._lock = threading.Lock()

    def _cancelled(self) -> bool:
        if self._closed.is_set():
            return True
        if isinstance(self._cancel, threading.Event):
            return self._cancel.is_set()
        return bool(self._cancel and self._cancel())

    def prepare_frame(self, asset_ids: Iterable[str]) -> None:
        """Release decoders for clips that have left the active time range."""
        counts = Counter(asset_ids)
        with self._lock:
            if self._active_counts == counts:
                return
            self._active_counts = counts
            remaining = Counter(cursor.asset_id for cursor in self._cursors)
            for cursor in self._cursors.copy():
                if remaining[cursor.asset_id] > counts[cursor.asset_id]:
                    self._cursors.remove(cursor)
                    remaining[cursor.asset_id] -= 1
                    cursor.close()

    def get_frame(self, asset_id: str, time_ms: float) -> np.ndarray:
        with self._lock:
            if self._cancelled():
                raise VideoCancelled("已取消视频解码")
            if asset_id not in self._assets:
                raise VideoError(f"找不到节目引用的视频：{asset_id}")
            if asset_id not in self._media:
                self._media[asset_id] = _probe(self._assets[asset_id].path, self._cancelled)
            media = self._media[asset_id]
            target_us = media.start_us + round(max(0, min(media.duration_ms, time_ms)) * 1000)
            return self._find_frame(asset_id, media, target_us)[1]

    def _find_frame(self, asset_id: str, media: _Media, target_us: int) -> _VideoFrame:
        best = None
        for cursor in self._cursors:
            if cursor.asset_id == asset_id and (distance := cursor.reuse_distance(target_us)) is not None:
                if best is None or distance < best[0]:
                    best = distance, cursor
        if best is not None:
            cursor = best[1]
            self._cursors.remove(cursor)
            try:
                frame = cursor.at(target_us)
            except BaseException:
                cursor.close()
                raise
            self._cursors.append(cursor)
            return frame

        if self._active_counts is not None:
            # Separate source times on overlapping clips can need independent decoders.
            same_asset = [cursor for cursor in self._cursors if cursor.asset_id == asset_id]
            if same_asset and len(same_asset) >= max(1, self._active_counts[asset_id]):
                self._cursors.remove(same_asset[0])
                same_asset[0].close()
        used_bytes = sum(self._media[cursor.asset_id].buffer_bytes for cursor in self._cursors)
        while self._cursors and (len(self._cursors) >= _MAX_DECODERS or
                                 used_bytes + media.buffer_bytes > _FRAME_BUFFER_BUDGET):
            # When all sources are active, retain a stable working set so the overflow
            # sources share the last slot instead of evicting every decoder on every frame.
            victim = self._cursors[0]
            if self._active_counts:
                order = {source: i for i, source in enumerate(self._active_counts)}
                victim = max(self._cursors, key=lambda cursor: order.get(cursor.asset_id, -1))
            self._cursors.remove(victim)
            used_bytes -= self._media[victim.asset_id].buffer_bytes
            victim.close()
        preroll_us = _SEEK_PREROLL_US
        while True:
            seek_us = target_us - preroll_us
            seek = seek_us if seek_us > max(0, media.start_us) else None
            cursor = _Cursor(asset_id, media, seek, self._cancelled)
            try:
                frame = cursor.at(target_us)
                if frame is not None and (frame[0] <= target_us or seek is None):
                    self._cursors.append(cursor)
                    return frame
            except BaseException:
                cursor.close()
                raise
            cursor.close()
            if seek is None:
                raise VideoError(f"视频不含可解码的画面：{media.path.name}")
            preroll_us *= 2

    def close(self) -> None:
        self._closed.set()
        with self._lock:
            for cursor in self._cursors:
                cursor.close()
            self._cursors.clear()

    def __enter__(self) -> VideoSource:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()
