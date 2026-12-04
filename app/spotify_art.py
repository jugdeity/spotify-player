"""从 Spotify 桌面端已缓存的公开歌曲元数据读取专辑封面。"""
from contextlib import closing
import os
from pathlib import Path
import re
import struct
import threading
import time

from . import spotify_playlist as playlist


# Spotify 为同一 track URI 分别存储 IdentityTrait 和 VisualIdentityTrait。
_KEY = re.compile(rb"!xmeta#cache#\x01([\xd2\xd3])#\$spotify:track:([A-Za-z0-9]{22})#")
_IMAGE = re.compile(rb"https://i\.scdn\.co/image/([0-9a-f]{40})")
_TYPE = b"type.googleapis.com/spotify.contentagnostic.v2."
_lock = threading.Lock()
_running = False
_next_check = 0.0
_tables = {}
_covers = {}


def _strings(data, field):
    """读取指定的重复 protobuf bytes 字段。"""
    pos = 0
    while pos < len(data):
        tag, pos = playlist._varint(data, pos)
        wire = tag & 7
        if wire == 2:
            size, pos = playlist._varint(data, pos)
            end = pos + size
            if end > len(data):
                raise ValueError("truncated protobuf")
            if tag >> 3 == field:
                yield data[pos:end]
            pos = end
        elif wire == 0:
            _, pos = playlist._varint(data, pos)
        elif wire in (1, 5):
            pos += 8 if wire == 1 else 4
        else:
            raise ValueError("unsupported protobuf field")


def _trait(value, kind):
    field = playlist._bytes_field
    message = field(value, 2)
    identity = kind == b"\xd2"
    expected = b"IdentityTrait" if identity else b"VisualIdentityTrait"
    if field(message, 1) != _TYPE + expected:
        return None
    payload = field(message, 2)
    if identity:
        title = field(payload, 2).decode()
        artists = [field(person, 1).decode() for person in _strings(payload, 5)]
        if title and artists:
            return title, artists
    else:
        # 只读取专辑图的第一组；同一记录还可包含画布或其它插图。
        for variant in _strings(field(payload, 1), 1):
            image = _IMAGE.fullmatch(field(field(variant, 1), 1))
            if image:
                return image[1].decode("ascii")
    return None


def _read_file(path, reader):
    records = {}
    with closing(reader(path)) as table:
        for row in table:
            key = _KEY.fullmatch(row.user_key)
            if not key:
                continue
            kind, track = key.groups()
            record_key = track, kind
            if row.seq <= records.get(record_key, (-1,))[0]:
                continue
            try:
                result = _trait(row.value, kind) if row.value else None
            except (ValueError, IndexError):
                result = None
            records[record_key] = row.seq, result
    return records


def _combine(tables):
    latest = {}
    for _, records in tables.values():
        for key, entry in records.items():
            if entry[0] > latest.get(key, (-1,))[0]:
                latest[key] = entry
    covers = {}
    for (track, kind), (_, song) in latest.items():
        if kind != b"\xd2" or not song:
            continue
        image = latest.get((track, b"\xd3"), (0, None))[1]
        if not image:
            continue
        title, artists = song
        for credit in (artists[0], ", ".join(artists)):
            key = playlist._norm(title), playlist._artist_names(credit)
            previous = covers.setdefault(key, image)
            if previous != image:
                covers[key] = None  # 同名同歌手的不同版本使用了不同封面。
    return covers


def _refresh():
    global _covers, _tables, _running
    try:
        from ccl_chromium_reader.storage_formats.ccl_leveldb import LdbFile, LogFile

        users = Path(os.environ["LOCALAPPDATA"]) / "Spotify" / "Users"
        profile = playlist._active_profile(users, int(time.monotonic() // 5))
        if not profile:
            with _lock:
                _tables, _covers = {}, {}
            return
        source = profile / "primary.ldb"
        tables = {}
        for path in source.iterdir():
            if path.suffix not in (".ldb", ".sst", ".log") or not path.stem.isdecimal():
                continue
            try:
                signature = playlist._version(path)
                cached = _tables.get(path)
                if cached and cached[0] == signature:
                    tables[path] = cached
                else:
                    reader = LogFile if path.suffix == ".log" else LdbFile
                    tables[path] = signature, _read_file(path, reader)
            except (OSError, ValueError, IndexError, EOFError, struct.error):
                continue  # 正在写入的日志可被 Spotify 独占，稍后重读。
        if len(tables) == len(_tables) and all(_tables.get(p) is t for p, t in tables.items()):
            return
        covers = _combine(tables)
        with _lock:
            _tables, _covers = tables, covers
    except (ImportError, OSError, KeyError):
        pass  # 本机没有可读元数据时，由调用方继续用已有封面来源。
    finally:
        with _lock:
            _running = False


def lookup(title, artist):
    """立即返回已知的 40 位官方封面 ID，未命中返回 None；后台增量刷新。"""
    global _running, _next_check
    with _lock:
        now = time.monotonic()
        if not _running and now >= _next_check:
            _running = True
            _next_check = now + 10
            threading.Thread(target=_refresh, daemon=True).start()
        return _covers.get((playlist._norm(title or ""), playlist._artist_names(artist or "")))
