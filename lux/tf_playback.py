"""LightNodeV2 LEDC export and a reference reader for archived .luxtf files."""

import csv
import os
import struct
import tempfile
import zlib
from collections import defaultdict
from collections.abc import Callable, Sequence
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path
from time import monotonic

import numpy as np

from .formats import COPY_BUFFER, CRC, FormatError, _check_cancel, validate_export_programs
from .hardware import hardware_address, hardware_wiring_issues
from .ledc import LEDCReader, LEDCWriter
from .models import MAX_PORT_PIXELS, PORT_COUNT, Layout, PlayerConfig, Program, Project
from .models import PlaybackPort as TFPort

TF_MAGIC = b"LUXTF\0\0\0"
TF_VERSION = 1
TF_HEADER = struct.Struct("<8sHHIII")
TF_PORT = struct.Struct("<H4s")
TF_HEADER_SIZE = TF_HEADER.size + PORT_COUNT * TF_PORT.size


@dataclass(frozen=True)
class ExportSummary:
    path: Path
    original_bytes: int
    output_bytes: int
    seconds: float

    @property
    def saved_percent(self) -> float:
        return (self.original_bytes - self.output_bytes) * 100 / self.original_bytes


@dataclass(frozen=True)
class _PortRoute:
    start: int
    count: int
    order: list[int]
    extract_white: bool
    sources: np.ndarray
    addresses: np.ndarray

    def write(self, output: np.ndarray, rgb: np.ndarray) -> None:
        if not len(self.sources):
            return
        channels = len(self.order)
        colors = rgb[self.sources]
        if channels == 4:
            white = colors.min(axis=1, keepdims=True) if self.extract_white else np.zeros_like(colors[:, :1])
            colors = np.concatenate((colors - white, white), axis=1)
        port = output[self.start:self.start + self.count * channels].reshape(self.count, channels)
        port[self.addresses] = colors[:, self.order]


@dataclass(frozen=True)
class _PlayerRoute:
    player: PlayerConfig
    ports: list[TFPort]
    routes: list[_PortRoute]
    frame_bytes: int

    def encode(self, rgb: np.ndarray) -> bytes:
        frame = np.zeros(self.frame_bytes, dtype=np.uint8)
        for route in self.routes:
            route.write(frame, rgb)
        return frame.tobytes()


def _compile_players(layout: Layout) -> list[_PlayerRoute]:
    indexed = defaultdict(list)
    for index, point in enumerate(layout.points):
        indexed[hardware_address(point)].append((index, point.index - 1))
    players = []
    for player in layout.players:
        routes = []
        ports = []
        offset = 0
        for port, config in enumerate(player.ports, 1):
            descriptor = TFPort(config.pixel_count, config.color_order)
            positions = np.array(indexed[player.number.casefold(), port], dtype=np.intp).reshape(-1, 2)
            routes.append(_PortRoute(offset, config.pixel_count, ["RGBW".index(c) for c in config.color_order],
                                     config.extract_white, positions[:, 0], positions[:, 1]))
            ports.append(descriptor)
            offset += descriptor.byte_count
        players.append(_PlayerRoute(player, ports, routes, offset))
    return players


class TFReader:
    def __init__(self, path: str | Path):
        self._file = Path(path).open("rb")
        try:
            self._read_header()
        except BaseException:
            self._file.close()
            raise

    def _read_header(self) -> None:
        data = self._file.read(TF_HEADER_SIZE)
        if len(data) != TF_HEADER_SIZE:
            raise FormatError("TF 播放文件头不完整。")
        magic, version, self.fps, self.program_number, self.frame_count, self.frame_bytes = TF_HEADER.unpack_from(data)
        if magic != TF_MAGIC or version != TF_VERSION:
            raise FormatError("TF 播放文件标识或版本无效。")
        if not 1 <= self.fps <= 60 or not self.program_number or not self.frame_count:
            raise FormatError("TF 播放文件的帧率、编号或帧数无效。")
        ports = []
        for pixel_count, order in TF_PORT.iter_unpack(data[TF_HEADER.size:]):
            if order[-1:] == b"\0":
                colors = order[:3]
                expected = b"RGB"
            else:
                colors = order
                expected = b"RGBW"
            if pixel_count > MAX_PORT_PIXELS or sorted(colors) != sorted(expected):
                raise FormatError("TF 播放文件的端口灯数或色序无效。")
            ports.append(TFPort(pixel_count, colors.decode("ascii")))
        self.ports = tuple(ports)
        if sum(port.byte_count for port in self.ports) != self.frame_bytes:
            raise FormatError("TF 播放文件的每帧长度与端口配置不符。")
        self._payload_bytes = self.frame_bytes * self.frame_count
        if os.fstat(self._file.fileno()).st_size != TF_HEADER_SIZE + self._payload_bytes + CRC.size:
            raise FormatError("TF 播放文件长度与文件头不符。")

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def close(self) -> None:
        self._file.close()

    def read_frame(self, index: int) -> bytes:
        if not 0 <= index < self.frame_count:
            raise IndexError("超出 TF 节目的帧范围。")
        self._file.seek(TF_HEADER_SIZE + index * self.frame_bytes)
        data = self._file.read(self.frame_bytes)
        if len(data) != self.frame_bytes:
            raise FormatError("TF 播放文件的帧数据不完整。")
        return data

    def verify(self, cancel: Callable[[], bool] | None = None) -> None:
        self._file.seek(TF_HEADER_SIZE)
        checksum = 0
        remaining = self._payload_bytes
        while remaining:
            _check_cancel(cancel)
            block = self._file.read(min(remaining, COPY_BUFFER))
            if not block:
                raise FormatError("TF 播放文件的帧数据不完整。")
            checksum = zlib.crc32(block, checksum)
            remaining -= len(block)
        if self._file.read(CRC.size) != CRC.pack(checksum):
            raise FormatError("TF 播放文件的 CRC-32 校验失败。")


def export_ledc(
    destination: str | Path, project: Project, programs: Sequence[Program],
    render: Callable[[Program, int], np.ndarray],
    progress: Callable[[int, int], None] | None = None,
    cancel: Callable[[], bool] | None = None,
    *, stage_progress: Callable[[int, int, str], None] | None = None,
) -> ExportSummary:
    started = monotonic()
    validate_export_programs(project, programs)
    issues = hardware_wiring_issues(project.layout, require_confirmed=True)
    if issues:
        raise ValueError(issues[0].message)
    target = Path(destination)
    if target.exists():
        raise FileExistsError(f"导出目录已存在：{target}")
    players = _compile_players(project.layout)
    total_frames = sum(program.frame_count for program in programs)
    interval = max(1, total_frames // 1_000)
    encode_units = total_frames * len(players)
    total_units = 2 * encode_units + 1
    finished = 0
    original_bytes = sum(
        TF_HEADER_SIZE + route.frame_bytes * program.frame_count + CRC.size
        for program in programs for route in players
    )
    output_bytes = 0
    expected_shape = (len(project.layout.points), 3)
    _check_cancel(cancel)
    if progress:
        progress(0, total_frames)
    if stage_progress:
        stage_progress(0, total_units, "编码")

    with tempfile.TemporaryDirectory(prefix=".ledc-", dir=target.parent) as work:
        output = Path(work) / "output"
        folders = [output / f"player-{route.player.number}" for route in players]
        for folder in folders:
            folder.mkdir(parents=True)
        for program_number, program in enumerate(programs, 1):
            _check_cancel(cancel)
            files = [folder / f"{program_number:03d}.ledc" for folder in folders]
            with ExitStack() as stack:
                writers = []
                for path, route in zip(files, players):
                    stream = stack.enter_context(path.open("wb"))
                    index_stream = stack.enter_context(tempfile.TemporaryFile(dir=work))
                    writers.append(LEDCWriter(stream, index_stream, route.ports, fps=program.fps,
                                              program_number=program_number, frame_count=program.frame_count))
                for index in range(program.frame_count):
                    _check_cancel(cancel)
                    rgb = np.asarray(render(program, index))
                    if rgb.shape != expected_shape or rgb.dtype != np.uint8:
                        raise ValueError("渲染器返回了无效的 RGB24 灯位帧。")
                    for writer, route in zip(writers, players):
                        writer.write(route.encode(rgb))
                    finished += 1
                    if finished == total_frames or finished % interval == 0:
                        if progress and finished < total_frames:
                            progress(finished, total_frames)
                        if stage_progress:
                            stage_progress(finished * len(players), total_units, "编码")
                for writer in writers:
                    writer.finish(cancel)
        verified_units = encode_units

        def report_verification(done: int, _total: int) -> None:
            if stage_progress:
                stage_progress(verified_units + done, total_units, verification_label)

        for program_number, program in enumerate(programs, 1):
            program_label = f"节目 {program_number:03d} · " if len(programs) > 1 else ""
            for device_index, (folder, route) in enumerate(zip(folders, players), 1):
                verification_label = (f"校验 · {program_label}设备 {device_index}/{len(players)}"
                                      f"（编号 {route.player.number}）")
                if stage_progress:
                    stage_progress(verified_units, total_units, verification_label)
                _check_cancel(cancel)
                path = folder / f"{program_number:03d}.ledc"
                with LEDCReader(path) as reader:
                    reader.verify(cancel=cancel, progress=report_verification if stage_progress else None)
                output_bytes += path.stat().st_size
                verified_units += program.frame_count
        if stage_progress:
            stage_progress(verified_units, total_units, "发布")
        with (output / "节目清单.csv").open("w", encoding="utf-8-sig", newline="") as manifest:
            rows = csv.writer(manifest)
            rows.writerow(("节目编号", "节目名称", "帧率", "帧数", "时长(ms)", "设备编号", "设备名称", "文件路径"))
            for number, program in enumerate(programs, 1):
                for folder, route in zip(folders, players):
                    _check_cancel(cancel)
                    rows.writerow((f"{number:03d}", program.name, program.fps, program.frame_count,
                                   program.duration_ms, route.player.number, route.player.name,
                                   f"{folder.name}/{number:03d}.ledc"))
        _check_cancel(cancel)
        if target.exists():
            raise FileExistsError(f"导出目录已存在：{target}")
        output.rename(target)
    if stage_progress:
        stage_progress(total_units, total_units, "完成")
    if progress:
        progress(total_frames, total_frames)
    return ExportSummary(target, original_bytes, output_bytes, monotonic() - started)


def main() -> None:
    import argparse

    parser = argparse.ArgumentParser(description="检查 LightNodeV2 的 .luxtf 播放文件")
    parser.add_argument("path", type=Path, help="待检查的播放文件")
    args = parser.parse_args()
    try:
        with TFReader(args.path) as reader:
            reader.verify()
            print(f"节目 {reader.program_number:03d}，{reader.fps} 帧/秒，共 {reader.frame_count} 帧")
            for index, port in enumerate(reader.ports, 1):
                print(f"DATA{index}  {port.pixel_count:>3} 颗  {port.color_order}")
            print(f"每帧 {reader.frame_bytes} 字节，CRC-32 校验通过。")
    except (FormatError, OSError) as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()
