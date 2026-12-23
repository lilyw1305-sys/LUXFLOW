"""Project, construction drawing, and desktop playback file formats."""

import json
import os
import re
import shutil
import stat
import struct
import tempfile
import zipfile
import zlib
from collections.abc import Callable, Iterator, Sequence
from contextlib import ExitStack, contextmanager
from dataclasses import asdict, dataclass, replace
from itertools import count
from pathlib import Path
from threading import Lock

import numpy as np

from .hardware import group_label, missing_groups, suggest_legacy_players, validate_players
from .models import (
    MAX_TRACKS, Asset, CancelledError, Clip, Fixture, Layout, PlayerConfig, Point,
    PortConfig, Preset, Program, Project, wire_indices,
)
from .procedural import SOURCE as PROCEDURAL, validate_parameters

VERSION = 2
SUPPORTED_VERSIONS = (1, VERSION)
PROJECT_MEDIA_VERSION = 3
PROJECT_VERSION = 4
PROJECT_MARKER = b"application/vnd.luxeditor.project"
PLAY_MAGIC = b"LUXPLAY\0"
PLAY_HEADER = struct.Struct("<8sII")
CRC = struct.Struct("<I")
MAX_METADATA = 64 * 1024 * 1024
COPY_BUFFER = 1024 * 1024
SAFE_ID = re.compile(r"[A-Za-z0-9_-]{1,128}\Z")
MEDIA_SUFFIXES = {".mp4", ".mov", ".mkv", ".webm"}
_session_cache: tempfile.TemporaryDirectory | None = None
_cache_lock = Lock()


class FormatError(ValueError):
    """An input file cannot be interpreted as a supported Lux file."""


@dataclass(frozen=True)
class PlaybackProgram:
    id: str
    name: str
    fps: int
    frame_count: int
    offset: int


@dataclass(frozen=True)
class CollectionResult:
    directory: Path
    path: Path
    media_count: int
    missing_assets: tuple[Asset, ...]


@contextmanager
def _temporary_output(path: Path) -> Iterator[Path]:
    descriptor, name = tempfile.mkstemp(prefix=".lux-", suffix=".tmp", dir=path.parent)
    os.close(descriptor)
    temporary = Path(name)
    try:
        yield temporary
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _encode(data: dict) -> bytes:
    encoded = json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
    if len(encoded) > MAX_METADATA:
        raise FormatError("文件描述数据超过 64 MiB。")
    return encoded


def _unique_json_object(pairs: list[tuple]) -> dict:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise FormatError("文件描述中含有重复字段。")
    return result


def _decode(encoded: bytes) -> dict:
    if not encoded or len(encoded) > MAX_METADATA:
        raise FormatError("文件描述数据的长度无效。")
    try:
        value = json.loads(encoded.decode("utf-8"), object_pairs_hook=_unique_json_object)
    except (ValueError, UnicodeError, RecursionError) as exc:
        raise FormatError("文件描述数据须为有效的 UTF-8 JSON。") from exc
    if not isinstance(value, dict):
        raise FormatError("文件描述数据必须是 JSON 对象。")
    return value


def _check_format(data: dict, kind: str) -> int:
    if data.get("format") != kind:
        raise FormatError(f"文件标识不匹配，应为 {kind}。")
    version = data.get("version")
    supported = (*SUPPORTED_VERSIONS, PROJECT_MEDIA_VERSION, PROJECT_VERSION) if kind == "luxproj" else SUPPORTED_VERSIONS
    if type(version) is not int or version not in supported:
        raise FormatError(f"当前版本无法打开 {kind} 文件版本 {version!r}。")
    return version


def _valid_text(value: object, *, required: bool = False) -> bool:
    return isinstance(value, str) and (not required or bool(value.strip()))


def _valid_number(value: object) -> bool:
    return type(value) in (int, float) and -1e15 <= value <= 1e15


def _valid_integer(value: object, minimum: int = 0, maximum: int = 2**53 - 1) -> bool:
    return type(value) is int and minimum <= value <= maximum


def _validate_ids(items: Sequence, label: str) -> set[str]:
    result = set()
    for item in items:
        if not isinstance(item.id, str) or not SAFE_ID.fullmatch(item.id) or item.id in result:
            raise FormatError(f"{label}包含无效或重复的 ID。")
        result.add(item.id)
    return result


def _validate_layout(layout: Layout) -> None:
    if not _valid_text(layout.name, required=True):
        raise FormatError("布灯图名称不能为空。")
    if not _valid_number(layout.grid_mm) or not 0.001 <= layout.grid_mm <= 1_000_000:
        raise FormatError("布灯网格间距必须在 0.001 至 1,000,000 mm 之间。")
    validate_players(layout.players)
    _validate_ids(layout.points, "灯位")
    fixture_ids = _validate_ids(layout.fixtures, "灯组")
    for fixture in layout.fixtures:
        if fixture.kind not in ("strip", "block", "screen", "irregular") or not _valid_text(fixture.name):
            raise FormatError("布灯图包含无效的灯组。")
        for vertex in fixture.vertices:
            if not isinstance(vertex, (list, tuple)) or len(vertex) != 2 or not all(map(_valid_number, vertex)):
                raise FormatError(f"灯组 {fixture.name} 的轮廓坐标无效。")
    for point in layout.points:
        if not (_valid_number(point.x_mm) and _valid_number(point.y_mm)):
            raise FormatError(f"灯位 {point.id} 的坐标无效。")
        if not all(map(_valid_text, (point.group, point.controller, point.port, point.fixture_id))):
            raise FormatError(f"灯位 {point.id} 的分组或接线字段无效。")
        if not _valid_integer(point.index) or (point.fixture_id and point.fixture_id not in fixture_ids):
            raise FormatError(f"灯位 {point.id} 的接线序号或所属灯组无效。")


def _validate_program(program: Program, assets: set[str]) -> None:
    if not (_valid_text(program.name, required=True) and _valid_integer(program.fps, 1, 60)
            and _valid_integer(program.duration_ms, 1, 2**31 - 1)
            and _valid_integer(program.track_count, 1, MAX_TRACKS)):
        raise FormatError("节目名称、帧率、时长或轨道数量无效。")
    _validate_ids(program.clips, f"节目 {program.name} 的片段")
    group_sources: dict[str, str] = {}
    for clip in program.clips:
        times = clip.start_ms, clip.source_in_ms, clip.fade_in_ms, clip.fade_out_ms
        if not (type(clip.until_end) is bool and (not clip.until_end or clip.kind == "effect")
                and all(map(_valid_integer, times)) and _valid_integer(clip.duration_ms, 1)
                and clip.start_ms < clip.end_in(program.duration_ms) <= program.duration_ms
                and _valid_integer(clip.track, 0, MAX_TRACKS - 1)):
            raise FormatError(f"节目 {program.name} 的片段时间或轨道无效。")
        if not (_valid_text(clip.name) and _valid_text(clip.source, required=True)
                and clip.kind in ("effect", "video") and clip.blend in ("normal", "add")
                and _valid_number(clip.opacity) and 0 <= clip.opacity <= 1
                and isinstance(clip.params, dict) and isinstance(clip.target_groups, list)
                and all(map(_valid_text, clip.target_groups))):
            raise FormatError(f"节目 {program.name} 的片段参数无效。")
        if clip.kind == "video" and clip.source not in assets:
            raise FormatError(f"片段 {clip.name} 引用了工程中不存在的视频。")
        if clip.kind == "effect" and clip.source == PROCEDURAL:
            _validate_effect_definition(clip.name, clip.params)
        group_id = clip.effect_group_id
        if not isinstance(group_id, str) or group_id and (clip.kind != "effect" or not SAFE_ID.fullmatch(group_id)):
            raise FormatError(f"片段 {clip.name} 的效果联动组无效。")
        if group_id and group_sources.setdefault(group_id, clip.source) != clip.source:
            raise FormatError(f"节目 {program.name} 的联动组包含不同类型的效果。")


def _validate_project(project: Project) -> None:
    _validate_ids([project], "工程")
    _validate_ids(project.programs, "节目")
    asset_ids = _validate_ids(project.assets, "素材")
    _validate_ids(project.presets, "预设")
    if not _valid_text(project.name, required=True):
        raise FormatError("工程名称不能为空。")
    _validate_layout(project.layout)
    for program in project.programs:
        _validate_program(program, asset_ids)
    for asset in project.assets:
        if not (_valid_text(asset.name, required=True) and _valid_integer(asset.duration_ms, 1)
                and _valid_integer(asset.width, 1) and _valid_integer(asset.height, 1)):
            raise FormatError("工程中的素材元数据无效。")
    for preset in project.presets:
        if not (_valid_text(preset.name, required=True) and _valid_text(preset.effect, required=True)
                and isinstance(preset.params, dict)):
            raise FormatError("工程中的自定义预设无效。")
        if preset.effect == PROCEDURAL:
            _validate_effect_definition(preset.name, preset.params)


def _validate_effect_definition(name, params):
    try:
        validate_parameters(params)
    except ValueError as error:
        raise FormatError(f"自定义效果「{name}」无效。{error}") from error


def _layout_from_data(data: dict, version: int) -> Layout:
    if not isinstance(data["points"], list) or not isinstance(data["fixtures"], list):
        raise FormatError("布灯图的灯位和灯组须为列表。")
    layout = Layout(
        points=[Point(**item) for item in data["points"]],
        fixtures=[Fixture(**item) for item in data["fixtures"]],
    )
    if version >= 2:
        layout.name = data["name"]
        layout.grid_mm = data.get("grid_mm", layout.grid_mm)
        if not isinstance(data["players"], list):
            raise FormatError("布灯图的播放器须为列表。")
        for item in data["players"]:
            if not isinstance(item["ports"], list):
                raise FormatError("播放器的输出端口须为列表。")
            layout.players.append(PlayerConfig(**{**item, "ports": [PortConfig(**port) for port in item["ports"]]}))
    _validate_layout(layout)
    return layout


def _asset_entry(asset: Asset) -> str:
    return f"assets/{asset.id}"


def _linked_asset_path(location: object, base: Path) -> Path:
    if not isinstance(location, str) or not location.strip() or "\0" in location:
        raise FormatError("视频素材的引用路径无效。")
    path = Path(location)
    if path.is_absolute():
        return path
    if path.anchor or not path.parts or ".." in path.parts:
        raise FormatError("视频素材的相对路径须位于工程目录内。")
    return base / path


def _migration_directory(project_path: Path) -> Path:
    name = f"{project_path.stem}-素材"
    index = 1
    while True:
        folder = project_path.with_name(name if index == 1 else f"{name}-{index}")
        try:
            folder.mkdir()
            return folder
        except FileExistsError:
            index += 1


def save_project(path: str | Path, project: Project) -> dict[str, Path]:
    """Save linked assets and return durable paths for the migrated embedded media."""
    _validate_project(project)
    target = Path(os.path.abspath(path))
    paths = {}
    for asset in project.assets:
        if asset.path is None or "\0" in os.fspath(asset.path):
            raise FormatError(f"视频素材《{asset.name}》缺少引用路径。")
        paths[asset.id] = Path(os.path.abspath(asset.path))

    programs = [asdict(program) for program in project.programs]
    for program in programs:
        for clip in program["clips"]:
            if not clip["until_end"]:
                del clip["until_end"]
            if not clip["effect_group_id"]:
                del clip["effect_group_id"]
    with ExitStack() as rollback:
        migrated = {}
        embedded = [asset for asset in project.assets if asset.embedded]
        if embedded:
            directory = _migration_directory(target)
            rollback.callback(directory.rmdir)
            for number, asset in enumerate(embedded, 1):
                source = paths[asset.id]
                destination = directory / f"{number}-{asset.id}{source.suffix}"
                try:
                    with source.open("rb") as media, destination.open("xb") as output:
                        rollback.callback(destination.unlink, missing_ok=True)
                        shutil.copyfileobj(media, output, COPY_BUFFER)
                        output.flush()
                        os.fsync(output.fileno())
                except FileNotFoundError as exc:
                    raise FileNotFoundError(f"找不到旧工程内嵌的视频素材《{asset.name}》。") from exc
                paths[asset.id] = migrated[asset.id] = destination

        assets = []
        for asset in project.assets:
            location = paths[asset.id]
            if location != target.parent and location.is_relative_to(target.parent):
                location = location.relative_to(target.parent)
            assets.append({
                "id": asset.id, "name": asset.name, "duration_ms": asset.duration_ms,
                "width": asset.width, "height": asset.height, "path": location.as_posix(),
            })
        has_custom = (any(preset.effect == PROCEDURAL for preset in project.presets)
                      or any(clip.kind == "effect" and clip.source == PROCEDURAL
                             for program in project.programs for clip in program.clips))
        manifest = _encode({
            "format": "luxproj", "version": PROJECT_VERSION if has_custom else PROJECT_MEDIA_VERSION,
            "id": project.id, "name": project.name,
            "layout": asdict(project.layout), "programs": programs,
            "assets": assets, "presets": [asdict(p) for p in project.presets],
        })
        with _temporary_output(target) as temporary:
            with zipfile.ZipFile(temporary, "w", allowZip64=True) as archive:
                archive.writestr("mimetype", PROJECT_MARKER)
                archive.writestr("project.json", manifest, compress_type=zipfile.ZIP_DEFLATED)
        rollback.pop_all()
    return migrated


def _portable_name(name: str, fallback: str) -> str:
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).strip().rstrip(". ")[:110].rstrip(". ")
    if not name:
        return fallback
    if re.fullmatch(r"(CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])", name.split(".")[0], re.I):
        return "_" + name
    return name


def _collect_media(
    source: Path | None, destination: Path, cancel: Callable[[], bool] | None,
) -> bool:
    if source is None:
        return False
    try:
        mode = source.stat().st_mode
    except (FileNotFoundError, NotADirectoryError):
        return False
    if not stat.S_ISREG(mode):
        return False
    with source.open("rb") as stream, destination.open("xb") as target:
        while chunk := stream.read(COPY_BUFFER):
            _check_cancel(cancel)
            target.write(chunk)
    return True


def collect_project(
    directory: str | Path, project: Project, *, cancel: Callable[[], bool] | None = None,
) -> CollectionResult:
    """Publish a movable copy and keep relative references for unavailable assets."""
    _validate_project(project)
    _check_cancel(cancel)
    parent = Path(directory).resolve(strict=True)
    stem = _portable_name(project.name, "灯光工程")
    filename = f"{stem}.luxproj"
    with tempfile.TemporaryDirectory(prefix=".lux-collect-", dir=parent) as temporary:
        staging = Path(temporary) / "output"
        staging.mkdir()
        media = staging / "素材"
        if project.assets:
            media.mkdir()
        collected: list[Asset] = []
        missing: list[Asset] = []
        used_names: set[str] = set()
        sources: dict[Path, tuple[Path, bool]] = {}
        copied = 0
        for asset in project.assets:
            _check_cancel(cancel)
            source = Path(asset.path).resolve() if asset.path is not None else None
            if source is not None and source in sources:
                destination, available = sources[source]
            else:
                basename = _portable_name(asset.name if asset.embedded or source is None else source.name, asset.id)
                destination = media / basename
                for number in count(2):
                    if destination.name.casefold() not in used_names:
                        break
                    destination = media / f"{Path(basename).stem}-{number}{Path(basename).suffix}"
                used_names.add(destination.name.casefold())
                available = _collect_media(source, destination, cancel)
                copied += int(available)
                if source is not None:
                    sources[source] = destination, available
            if not available:
                missing.append(asset)
            collected.append(replace(asset, path=destination, embedded=False))
        save_project(staging / filename, replace(project, assets=collected))
        prefix = f"{stem}-收集"
        for number in count(1):
            _check_cancel(cancel)
            output = parent / (prefix if number == 1 else f"{prefix}-{number}")
            if os.path.lexists(output):
                continue
            try:
                staging.rename(output)
            except OSError:
                if os.path.lexists(output):
                    continue
                raise
            return CollectionResult(output, output / filename, copied, tuple(missing))


def _new_cache_directory(cache_dir: str | Path | None) -> Path:
    global _session_cache
    if cache_dir is None:
        with _cache_lock:
            if _session_cache is None:
                _session_cache = tempfile.TemporaryDirectory(prefix="luxeditor-")
            cache_dir = _session_cache.name
    return Path(tempfile.mkdtemp(prefix="media-", dir=cache_dir))


def load_project(path: str | Path, cache_dir: str | Path | None = None) -> Project:
    path = Path(os.path.abspath(path))
    try:
        with zipfile.ZipFile(path, "r", allowZip64=True) as archive:
            entries = archive.namelist()
            if len(set(entries)) != len(entries):
                raise FormatError("工程包包含重复条目。")
            with archive.open("mimetype") as marker:
                if marker.read(len(PROJECT_MARKER) + 1) != PROJECT_MARKER:
                    raise FormatError("此文件不是光序 LUXFLOW 工程。")
            with archive.open("project.json") as source:
                data = _decode(source.read(MAX_METADATA + 1))
            version = _check_format(data, "luxproj")

            if not all(isinstance(data[key], list) for key in ("assets", "programs", "presets")):
                raise FormatError("工程的素材、节目和预设须为列表。")
            assets = []
            legacy_assets = []
            for item in data["assets"]:
                asset = Asset(id=item["id"], name=item["name"], duration_ms=item["duration_ms"],
                              width=item["width"], height=item["height"])
                if version >= PROJECT_MEDIA_VERSION:
                    asset.path = _linked_asset_path(item["path"], path.parent)
                else:
                    asset.embedded = True
                    legacy_assets.append((asset, item["suffix"]))
                assets.append(asset)
            programs = []
            for item in data["programs"]:
                if not isinstance(item["clips"], list):
                    raise FormatError("节目的片段须为列表。")
                clips = [Clip(**clip) for clip in item["clips"]]
                programs.append(Program(**{**item, "clips": clips}))
            project = Project(
                id=data["id"], name=data["name"], layout=_layout_from_data(data["layout"], version),
                programs=programs,
                assets=assets,
                presets=[Preset(**item) for item in data["presets"]],
            )
            _validate_project(project)
            if version == 1:
                project.layout.name = f"{project.name}布灯图"
                suggest_legacy_players(project.layout)
            if not legacy_assets:
                return project

            directory = _new_cache_directory(cache_dir)
            try:
                for number, (asset, suffix) in enumerate(legacy_assets, 1):
                    if suffix != "" and suffix not in MEDIA_SUFFIXES:
                        raise FormatError(f"素材《{asset.name}》的文件类型无效。")
                    asset.path = directory / f"{number}-{asset.id}{suffix}"
                    with archive.open(_asset_entry(asset)) as source, asset.path.open("wb") as destination:
                        shutil.copyfileobj(source, destination, COPY_BUFFER)
            except BaseException:
                for extracted in directory.iterdir():
                    extracted.unlink()
                directory.rmdir()
                raise
            return project
    except FormatError:
        raise
    except (zipfile.BadZipFile, KeyError, TypeError, AttributeError, ValueError, OverflowError) as exc:
        raise FormatError("工程文件内容不完整或已损坏。") from exc


def write_map(path: str | Path, layout: Layout) -> None:
    _validate_layout(layout)
    data = {"format": "luxmap", "version": VERSION, "unit": "mm", "layout": asdict(layout)}
    with _temporary_output(Path(path)) as temporary:
        temporary.write_bytes(_encode(data))


def read_map(path: str | Path) -> Layout:
    with Path(path).open("rb") as source:
        data = _decode(source.read(MAX_METADATA + 1))
    version = _check_format(data, "luxmap")
    try:
        if data["unit"] != "mm":
            raise FormatError("布灯图的单位须为毫米。")
        layout = _layout_from_data(data["layout"], version)
        if version == 1:
            layout.name = Path(path).stem or layout.name
            suggest_legacy_players(layout)
        return layout
    except FormatError:
        raise
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        raise FormatError(f"布灯图数据无效。{exc}") from exc


def _check_cancel(cancel: Callable[[], bool] | None) -> None:
    if cancel is not None and cancel():
        raise CancelledError("操作已取消。")


class PlaybackReader:
    def __init__(self, path: str | Path):
        self._file = Path(path).open("rb")
        self._lock = Lock()
        try:
            self._read_directory()
        except BaseException:
            self.close()
            raise

    def _read_directory(self) -> None:
        raw = self._file.read(PLAY_HEADER.size)
        if len(raw) != PLAY_HEADER.size:
            raise FormatError("播放文件的文件头不完整。")
        magic, version, metadata_size = PLAY_HEADER.unpack(raw)
        if magic != PLAY_MAGIC:
            raise FormatError("此文件不是光序 LUXFLOW 播放文件。")
        if version not in SUPPORTED_VERSIONS:
            raise FormatError(f"当前版本无法播放版本 {version} 的文件。")
        if not 0 < metadata_size <= MAX_METADATA:
            raise FormatError("播放文件索引长度无效。")
        encoded = self._file.read(metadata_size)
        if len(encoded) != metadata_size:
            raise FormatError("播放文件索引不完整。")
        self._payload_offset = PLAY_HEADER.size + metadata_size
        data = _decode(encoded)
        try:
            self.layout = _layout_from_data(data["layout"], version)
            order = wire_indices(self.layout, allow_gaps=version >= 2)
            if data["pixel_format"] != "RGB24" or order != list(range(len(order))):
                raise FormatError("播放文件的颜色格式或灯位排列无效。")
            self.frame_bytes = len(order) * 3
            if not isinstance(data["programs"], list):
                raise FormatError("播放节目索引须为列表。")
            self.programs = [PlaybackProgram(**item) for item in data["programs"]]
            if not self.programs:
                raise FormatError("播放文件中没有节目。")
            _validate_ids(self.programs, "播放节目")
            offset = 0
            for program in self.programs:
                if not (_valid_text(program.name, required=True) and _valid_integer(program.fps, 1, 60)
                        and _valid_integer(program.frame_count, 1, 2**31 - 1) and _valid_integer(program.offset)
                        and program.offset == offset):
                    raise FormatError("播放节目索引无效。")
                offset += program.frame_count * self.frame_bytes + CRC.size
            if os.fstat(self._file.fileno()).st_size != self._payload_offset + offset:
                raise FormatError("播放文件长度与节目索引不符。")
            self._by_id = {program.id: program for program in self.programs}
        except FormatError:
            raise
        except (KeyError, ValueError, TypeError, AttributeError) as exc:
            raise FormatError("播放文件索引内容无效。") from exc

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def close(self) -> None:
        with self._lock:
            self._file.close()

    def read_frame(self, program_id: str, index: int) -> bytes:
        program = self._by_id[program_id]
        if not _valid_integer(index, 0, program.frame_count - 1):
            raise IndexError("播放帧超出节目范围。")
        with self._lock:
            self._file.seek(self._payload_offset + program.offset + index * self.frame_bytes)
            raw = self._file.read(self.frame_bytes)
        if len(raw) != self.frame_bytes:
            raise FormatError("播放文件的帧数据不完整。")
        return raw

    def verify(self, progress: Callable[[int, int], None] | None = None,
               cancel: Callable[[], bool] | None = None) -> None:
        total = sum(program.frame_count for program in self.programs) * self.frame_bytes
        processed = 0
        with self._lock:
            for program in self.programs:
                self._file.seek(self._payload_offset + program.offset)
                remaining = program.frame_count * self.frame_bytes
                checksum = 0
                while remaining:
                    _check_cancel(cancel)
                    block = self._file.read(min(COPY_BUFFER, remaining))
                    if not block:
                        raise FormatError(f"节目《{program.name}》的帧数据不完整。")
                    checksum = zlib.crc32(block, checksum)
                    remaining -= len(block)
                    processed += len(block)
                    if progress is not None:
                        progress(processed, total)
                if self._file.read(CRC.size) != CRC.pack(checksum):
                    raise FormatError(f"节目《{program.name}》的帧数据校验失败。")


def validate_export_programs(project: Project, programs: Sequence[Program]) -> None:
    if not programs:
        raise ValueError("请选择要导出的节目。")
    _validate_project(project)
    _validate_ids(programs, "导出节目")
    asset_ids = {asset.id for asset in project.assets}
    for program in programs:
        _validate_program(program, asset_ids)
    unresolved = missing_groups(project.layout, programs)
    if unresolved:
        program, clip, names = unresolved[0]
        raise ValueError(f"节目《{program.name}》的片段「{clip.name}」缺少分组 {'、'.join(map(group_label, names))}。")


def export_playback(
    path: str | Path, project: Project, programs: Sequence[Program],
    render: Callable[[Program, int], np.ndarray],
    progress: Callable[[int, int], None] | None = None,
    cancel: Callable[[], bool] | None = None,
) -> None:
    validate_export_programs(project, programs)
    order = wire_indices(project.layout, allow_gaps=True)
    order_array = np.array(order, dtype=np.intp)
    layout = replace(project.layout, points=[project.layout.points[index] for index in order])
    frame_bytes = len(order) * 3
    offset = 0
    entries = []
    for program in programs:
        entries.append(PlaybackProgram(program.id, program.name, program.fps, program.frame_count, offset))
        offset += program.frame_count * frame_bytes + CRC.size
        if offset > 2**53 - 1:
            raise ValueError("所选节目的帧数据超过格式支持的大小。")

    metadata = _encode({"pixel_format": "RGB24", "layout": asdict(layout),
                        "programs": [asdict(entry) for entry in entries]})
    total = sum(program.frame_count for program in programs)
    progress_interval = max(1, total // 1_000)
    done = 0
    if progress is not None:
        progress(done, total)
    _check_cancel(cancel)
    with _temporary_output(Path(path)) as temporary:
        with temporary.open("wb") as destination:
            destination.write(PLAY_HEADER.pack(PLAY_MAGIC, VERSION, len(metadata)))
            destination.write(metadata)
            for program in programs:
                checksum = 0
                for index in range(program.frame_count):
                    _check_cancel(cancel)
                    frame = np.asarray(render(program, index))
                    if frame.shape != (len(order), 3) or frame.dtype != np.uint8:
                        raise ValueError("渲染器返回了无效的 RGB24 灯位帧。")
                    raw = frame[order_array].tobytes()
                    destination.write(raw)
                    checksum = zlib.crc32(raw, checksum)
                    done += 1
                    if progress is not None and (done == total or done % progress_interval == 0):
                        progress(done, total)
                destination.write(CRC.pack(checksum))
            destination.flush()
            os.fsync(destination.fileno())
        with PlaybackReader(temporary) as reader:
            reader.verify(cancel=cancel)
        _check_cancel(cancel)
