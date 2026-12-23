"""Streaming LEDC v1 codec and reference reader for physical LED output."""

import os
import struct
import zlib
from bisect import bisect_right
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

import numpy as np

from .formats import COPY_BUFFER, CRC, FormatError, _check_cancel
from .models import PlaybackPort


MAGIC = b"LEDC"
VERSION = 1
KEY_INTERVAL = 60
KEY_FLAG = 0x01
HEADER = struct.Struct("<4s6H4IQ")
PORT = struct.Struct("<HB4sB")
FRAME = struct.Struct("<BBH")
INDEX = struct.Struct("<Q")
U16 = struct.Struct("<H")
MAX_PAYLOAD = 0xFFFF
RAW, RLE, DELTA, HOLD, DELTA_RLE = range(5)


@dataclass(frozen=True)
class _Span:
    first: int
    pixels: int
    byte_offset: int
    channels: int

    @property
    def end(self) -> int:
        return self.first + self.pixels


@dataclass(frozen=True)
class _Records:
    colors: np.ndarray
    positions: np.ndarray
    indices: np.ndarray | None = None
    counts: np.ndarray | None = None

    def pack(self) -> bytes:
        fields = []
        if self.indices is not None:
            fields.append(("index", "<u2"))
        if self.counts is not None:
            fields.append(("count", "<u2"))
        fields.append(("color", "u1", self.colors.shape[1]))
        records = np.empty(len(self.positions), dtype=fields)
        if self.indices is not None:
            records["index"] = self.indices
        if self.counts is not None:
            records["count"] = self.counts
        records["color"] = self.colors[self.positions]
        return records.tobytes()


class FrameCodec:
    def __init__(self, ports: Sequence[PlaybackPort]):
        spans = []
        pixels = frame_bytes = 0
        for port in ports:
            channels = len(port.color_order)
            if sorted(port.color_order) not in (list("BGR"), list("BGRW")):
                raise FormatError("LEDC 端口的色序无效。")
            if not 0 <= port.pixel_count <= MAX_PAYLOAD:
                raise FormatError("LEDC 端口的灯珠数量无效。")
            if port.pixel_count:
                spans.append(_Span(pixels, port.pixel_count, frame_bytes, channels))
            pixels += port.pixel_count
            frame_bytes += port.byte_count
        if frame_bytes > MAX_PAYLOAD:
            raise FormatError("LEDC 每帧原始字节数超过 65535。")
        self.pixel_count = pixels
        self.frame_bytes = frame_bytes
        self._spans = tuple(spans)
        self._starts = tuple(span.first for span in spans)

    def encode(self, frame: bytes, previous: bytes | None, *, keyframe: bool) -> tuple[int, bytes]:
        if len(frame) != self.frame_bytes or (previous is not None and len(previous) != self.frame_bytes):
            raise FormatError("LEDC 帧字节数与端口配置不符。")
        if not keyframe:
            if previous is None:
                raise FormatError("LEDC 非关键帧缺少前一帧。")
            if frame == previous:
                return HOLD, b""

        records = {RLE: [], DELTA: [], DELTA_RLE: []}
        sizes = {RAW: self.frame_bytes, RLE: 0}
        if not keyframe:
            sizes.update({DELTA: 0, DELTA_RLE: 0})
        for span in self._spans:
            channels = span.channels
            words = np.frombuffer(frame, dtype=f"V{channels}", count=span.pixels, offset=span.byte_offset)
            colors = words.view(np.uint8).reshape(span.pixels, channels)
            starts = np.r_[0, np.flatnonzero(words[1:] != words[:-1]) + 1]
            records[RLE].append(_Records(colors, starts, counts=np.diff(starts, append=span.pixels)))
            sizes[RLE] += len(starts) * (2 + channels)
            if keyframe:
                continue
            old = np.frombuffer(previous, dtype=words.dtype, count=span.pixels, offset=span.byte_offset)
            changed = np.flatnonzero(words != old)
            if not changed.size:
                continue
            records[DELTA].append(_Records(colors, changed, indices=span.first + changed))
            sizes[DELTA] += len(changed) * (2 + channels)
            breaks = np.flatnonzero((np.diff(changed) != 1) | (words[changed[1:]] != words[changed[:-1]]))
            starts = changed[np.r_[0, breaks + 1]]
            ends = changed[np.r_[breaks, len(changed) - 1]]
            records[DELTA_RLE].append(_Records(colors, starts, span.first + starts, ends - starts + 1))
            sizes[DELTA_RLE] += len(starts) * (4 + channels)

        mode = min(sizes, key=sizes.__getitem__)
        return mode, frame if mode == RAW else b"".join(record.pack() for record in records[mode])

    def decode(self, mode: int, payload: bytes, previous: bytes | None) -> bytes:
        if mode == RAW:
            if len(payload) != self.frame_bytes:
                raise FormatError("LEDC RAW 帧长度不正确。")
            return payload
        if mode == RLE:
            return self._decode_rle(payload)
        if mode not in (DELTA, HOLD, DELTA_RLE):
            raise FormatError("未知 LEDC 帧编码类型。")
        if previous is None or len(previous) != self.frame_bytes:
            raise FormatError("LEDC 增量帧缺少有效的前一帧。")
        if mode == HOLD:
            if payload:
                raise FormatError("LEDC HOLD 帧应无数据。")
            return previous
        return self._decode_delta(payload, previous, runs=mode == DELTA_RLE)

    def _decode_rle(self, payload: bytes) -> bytes:
        output = bytearray(self.frame_bytes)
        read = 0
        for span in self._spans:
            position = 0
            channels = span.channels
            while position < span.pixels:
                end = read + 2 + channels
                if end > len(payload):
                    raise FormatError("LEDC RLE 记录不完整。")
                count, = U16.unpack_from(payload, read)
                if not 1 <= count <= span.pixels - position:
                    raise FormatError("LEDC RLE 连续数量无效或跨端口。")
                start = span.byte_offset + position * channels
                output[start:start + count * channels] = payload[read + 2:end] * count
                position += count
                read = end
        if read != len(payload):
            raise FormatError("LEDC RLE 有多余数据。")
        return bytes(output)

    def _decode_delta(self, payload: bytes, previous: bytes, *, runs: bool) -> bytes:
        if not payload:
            raise FormatError("LEDC 增量帧没有记录。")
        output = bytearray(previous)
        read = next_index = 0
        prefix = 4 if runs else 2
        while read < len(payload):
            if read + prefix > len(payload):
                raise FormatError("LEDC 增量记录不完整。")
            index, = U16.unpack_from(payload, read)
            if not next_index <= index < self.pixel_count:
                raise FormatError("LEDC 增量索引越界、重复或顺序错误。")
            span = self._spans[bisect_right(self._starts, index) - 1]
            count = U16.unpack_from(payload, read + 2)[0] if runs else 1
            if not 1 <= count <= span.end - index:
                raise FormatError("LEDC DELTA_RLE 连续数量无效或跨端口。")
            end = read + prefix + span.channels
            if end > len(payload):
                raise FormatError("LEDC 增量颜色数据不完整。")
            start = span.byte_offset + (index - span.first) * span.channels
            output[start:start + count * span.channels] = payload[read + prefix:end] * count
            read = end
            next_index = index + count
        return bytes(output)


class LEDCWriter:
    def __init__(
        self, stream: BinaryIO, index_stream: BinaryIO, ports: Sequence[PlaybackPort],
        *, fps: int, program_number: int, frame_count: int,
    ):
        self._stream = stream
        self._index = index_stream
        self._codec = FrameCodec(ports)
        self._frame_count = frame_count
        header_size = HEADER.size + PORT.size * len(ports)
        if not ports or header_size > MAX_PAYLOAD:
            raise FormatError("LEDC 端口表大小无效。")
        if not 1 <= fps <= 60 or not 1 <= program_number <= 0xFFFFFFFF or not 1 <= frame_count <= 0xFFFFFFFF:
            raise FormatError("LEDC 帧率、节目编号或帧数无效。")
        self._header_values = (
            MAGIC, VERSION, header_size, fps, len(ports), KEY_INTERVAL, 0, program_number,
            frame_count, self._codec.pixel_count, self._codec.frame_bytes,
        )
        stream.write(HEADER.pack(*self._header_values, 0))
        for port in ports:
            order = port.color_order.encode("ascii")
            stream.write(PORT.pack(port.pixel_count, len(order), order, 0))
        self._previous = None
        self._written = 0
        self._crc = 0

    def write(self, frame: bytes) -> None:
        if self._written >= self._frame_count:
            raise FormatError("LEDC 写入帧数超过文件头的声明。")
        keyframe = self._written % KEY_INTERVAL == 0
        mode, payload = self._codec.encode(frame, self._previous, keyframe=keyframe)
        if keyframe:
            self._index.write(INDEX.pack(self._stream.tell()))
        self._stream.write(FRAME.pack(mode, KEY_FLAG if keyframe else 0, len(payload)))
        self._stream.write(payload)
        self._crc = zlib.crc32(frame, self._crc)
        self._previous = frame
        self._written += 1

    def finish(self, cancel: Callable[[], bool] | None = None) -> None:
        if self._written != self._frame_count:
            raise FormatError("LEDC 写入帧数与文件头的声明不符。")
        index_offset = self._stream.tell()
        self._index.seek(0)
        while block := self._index.read(COPY_BUFFER):
            _check_cancel(cancel)
            self._stream.write(block)
        self._stream.write(CRC.pack(self._crc))
        self._stream.seek(0)
        self._stream.write(HEADER.pack(*self._header_values, index_offset))


class LEDCReader:
    def __init__(self, path: str | Path):
        self._stream = Path(path).open("rb")
        try:
            self._read_header()
        except BaseException:
            self._stream.close()
            raise

    def _read_header(self) -> None:
        data = self._stream.read(HEADER.size)
        if len(data) != HEADER.size:
            raise FormatError("LEDC 文件头不完整。")
        (magic, version, self.header_size, self.fps, port_count, interval, reserved, self.program_number,
         self.frame_count, self.pixel_count, self.frame_bytes, self.index_offset) = HEADER.unpack(data)
        if magic != MAGIC or version != VERSION:
            raise FormatError("LEDC 文件标识或版本无效。")
        if reserved or not port_count or self.header_size != HEADER.size + port_count * PORT.size:
            raise FormatError("LEDC 文件头或端口表大小无效。")
        if interval != KEY_INTERVAL or not 1 <= self.fps <= 60 or not self.program_number or not self.frame_count:
            raise FormatError("LEDC 关键帧间隔、帧率、节目编号或帧数无效。")
        self.keyframe_count = (self.frame_count + KEY_INTERVAL - 1) // KEY_INTERVAL
        data_bytes = self.index_offset - self.header_size
        if not self.frame_count * FRAME.size <= data_bytes <= self.frame_count * (FRAME.size + self.frame_bytes):
            raise FormatError("LEDC 帧数据区的长度无效。")
        size = os.fstat(self._stream.fileno()).st_size
        if size != self.index_offset + self.keyframe_count * INDEX.size + CRC.size:
            raise FormatError("LEDC 文件长度与索引不符。")
        data = self._stream.read(port_count * PORT.size)
        ports = []
        for count, channels, order, reserved in PORT.iter_unpack(data):
            if reserved or channels not in (3, 4) or (channels == 3 and order[3] != 0):
                raise FormatError("LEDC 端口的通道数、色序或保留字节无效。")
            try:
                color_order = order[:channels].decode("ascii")
            except UnicodeDecodeError as exc:
                raise FormatError("LEDC 色序应为 ASCII。") from exc
            ports.append(PlaybackPort(count, color_order))
        self.ports = tuple(ports)
        self._codec = FrameCodec(ports)
        if (self.pixel_count, self.frame_bytes) != (self._codec.pixel_count, self._codec.frame_bytes):
            raise FormatError("LEDC 灯珠数或帧字节数与各端口配置不符。")
        if self._key_offset(0) != self.header_size:
            raise FormatError("LEDC 首个关键帧的索引无效。")

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def close(self) -> None:
        self._stream.close()

    def _key_offset(self, number: int) -> int:
        self._stream.seek(self.index_offset + number * INDEX.size)
        offset, = INDEX.unpack(self._stream.read(INDEX.size))
        if not self.header_size <= offset <= self.index_offset - FRAME.size:
            raise FormatError("LEDC 关键帧索引越界。")
        return offset

    def _read_frame(self, index: int, previous: bytes | None) -> bytes:
        start = self._stream.tell()
        if start + FRAME.size > self.index_offset:
            raise FormatError("LEDC 帧头不完整。")
        mode, flags, length = FRAME.unpack(self._stream.read(FRAME.size))
        keyframe = index % KEY_INTERVAL == 0
        if flags != (KEY_FLAG if keyframe else 0) or (keyframe and mode not in (RAW, RLE)):
            raise FormatError("LEDC 关键帧的标志或编码无效。")
        if length > self.frame_bytes or start + FRAME.size + length > self.index_offset:
            raise FormatError("LEDC 帧数据长度无效。")
        return self._codec.decode(mode, self._stream.read(length), previous)

    def read_frame(self, index: int) -> bytes:
        if not 0 <= index < self.frame_count:
            raise IndexError("超出 LEDC 节目的帧范围。")
        block = index // KEY_INTERVAL
        self._stream.seek(self._key_offset(block))
        keyframe = block * KEY_INTERVAL
        frame = self._read_frame(keyframe, None)
        for current in range(keyframe + 1, index + 1):
            frame = self._read_frame(current, frame)
        return frame

    def iter_frames(self, cancel: Callable[[], bool] | None = None) -> Iterator[bytes]:
        self._stream.seek(self.header_size)
        frame = None
        for index in range(self.frame_count):
            _check_cancel(cancel)
            if index % KEY_INTERVAL == 0:
                position = self._stream.tell()
                if self._key_offset(index // KEY_INTERVAL) != position:
                    raise FormatError("LEDC 关键帧索引与帧位置不符。")
                self._stream.seek(position)
            frame = self._read_frame(index, frame)
            yield frame
        if self._stream.tell() != self.index_offset:
            raise FormatError("LEDC 帧数与帧数据区长度不符。")

    def verify(self, cancel: Callable[[], bool] | None = None, *,
               progress: Callable[[int, int], None] | None = None) -> None:
        checksum = 0
        interval = max(1, self.frame_count // 500)
        for count, frame in enumerate(self.iter_frames(cancel), 1):
            checksum = zlib.crc32(frame, checksum)
            if progress and count < self.frame_count and count % interval == 0:
                progress(count, self.frame_count)
        _check_cancel(cancel)
        self._stream.seek(-CRC.size, os.SEEK_END)
        if self._stream.read(CRC.size) != CRC.pack(checksum):
            raise FormatError("LEDC 解压帧的 CRC-32 校验失败。")
        if progress:
            progress(self.frame_count, self.frame_count)


def main() -> None:
    import argparse

    parser = argparse.ArgumentParser(description="校验 LEDC 无损压缩播放文件")
    parser.add_argument("path", type=Path)
    args = parser.parse_args()
    try:
        with LEDCReader(args.path) as reader:
            reader.verify()
            print(f"节目 {reader.program_number:03d}，{reader.fps} 帧/秒，共 {reader.frame_count} 帧")
            for index, port in enumerate(reader.ports, 1):
                print(f"DATA{index}  {port.pixel_count:>3} 颗  {port.color_order}")
            print(f"每帧解压为 {reader.frame_bytes} 字节，{reader.keyframe_count} 个关键帧，CRC-32 校验通过。")
    except (FormatError, OSError) as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()
