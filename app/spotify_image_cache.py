"""从 Windows Spotify 的 Chromium HTTP 缓存只读获取已知封面。"""
import ctypes
import msvcrt
import os
import re
import struct
import threading
import time
from ctypes import wintypes
from pathlib import Path


_CDN_URL = re.compile(
    rb"https://(?:i\.scdn\.co|image-cdn-(?:ak|fa)\.spotifycdn\.com)/image/([0-9a-f]{40})"
)
_HEADER = 8192
_ENTRY = 256
_MAX_INDEX = 32 * 1024 * 1024
_MAX_IMAGE = 4 * 1024 * 1024
_index = {}
_refresh_at = 0.0
_lock = threading.Lock()

_create_file = ctypes.WinDLL("kernel32", use_last_error=True).CreateFileW
_create_file.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                         wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
_create_file.restype = wintypes.HANDLE


def _read(path, offset, size):
    # Spotify 运行时，Windows 要求读取方同时允许对方读、写和删除。
    handle = _create_file(str(path), 0x80000000, 7, None, 3, 0x80, None)
    if handle == wintypes.HANDLE(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    with os.fdopen(msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY), "rb") as stream:
        stream.seek(offset)
        return stream.read(size)


def _entry(block, url):
    # Chromium blockfile 的 EntryStore。只接受完整键末尾单独的官方图片 URL。
    if len(block) != _ENTRY or struct.unpack_from("<i", block, 20)[0] != 0:
        return None
    key_size = struct.unpack_from("<I", block, 32)[0]
    if not 0 < key_size <= _ENTRY - 96:
        return None
    key = block[96:96 + key_size]
    if key != url and not key.endswith(b" " + url):
        return None
    size = struct.unpack_from("<i", block, 44)[0]
    address = struct.unpack_from("<I", block, 60)[0]
    if 0 < size <= _MAX_IMAGE and address & 0x80000000:
        return size, address
    return None


def _album_key(image_id):
    # Spotify 专辑图片的中间八位表示尺寸/编码。其他种类只认完整 ID。
    return image_id[:8] + image_id[16:] if image_id.startswith(b"ab67616d") else image_id


def _candidates(directory, image_id):
    global _index, _refresh_at
    with _lock:
        now = time.monotonic()
        if now >= _refresh_at:
            path = directory / "data_1"
            data = _read(path, 0, _MAX_INDEX + 1)
            entries = {}
            if len(data) <= _MAX_INDEX and data[:4] == b"\xc3\xca\x04\xc1":
                for match in _CDN_URL.finditer(data, _HEADER):
                    base = _HEADER + (match.start() - _HEADER) // _ENTRY * _ENTRY
                    url, variant = match[0], match[1]
                    entry = _entry(data[base:base + _ENTRY], url)
                    if entry:
                        small = variant[8:16] in (b"000011eb", b"00004851")
                        entries.setdefault(_album_key(variant), []).append(
                            (not small, entry[0], base, url)
                        )
            _index, _refresh_at = entries, now + 2
        return sorted(_index.get(_album_key(image_id), ()))


def _body(directory, size, address):
    kind = (address >> 28) & 7
    if kind == 0:
        return _read(directory / f"f_{address & 0x0fffffff:06x}", 0, size)
    block_size = {2: 256, 3: 1024, 4: 4096}.get(kind)
    if not block_size or size > (1 + ((address >> 24) & 3)) * block_size:
        return b""
    path = directory / f"data_{(address >> 16) & 255}"
    return _read(path, _HEADER + (address & 65535) * block_size, size)


def read_image(image_id):
    """输入 40 位 Spotify 图片 ID，返回 (图片字节, MIME 类型)；未命中返回 None。"""
    if not isinstance(image_id, str) or not re.fullmatch(r"[0-9a-fA-F]{40}", image_id):
        return None
    local = os.environ.get("LOCALAPPDATA")
    if not local:
        return None
    directory = Path(local) / "Spotify" / "Browser" / "Cache" / "Cache_Data"
    try:
        candidates = _candidates(directory, image_id.lower().encode("ascii"))
    except OSError:
        return None
    for _, _, base, url in candidates:
        try:
            # 活跃缓存可能复用块；每次从磁盘确认键和指针仍然属于同一张图。
            entry = _entry(_read(directory / "data_1", base, _ENTRY), url)
            if not entry:
                continue
            size, address = entry
            data = _body(directory, size, address)
            if len(data) != size or _entry(_read(directory / "data_1", base, _ENTRY), url) != entry:
                continue
            if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
                return data, "image/webp"
            if data.startswith(b"\xff\xd8\xff"):
                return data, "image/jpeg"
            if data.startswith(b"\x89PNG\r\n\x1a\n"):
                return data, "image/png"
        except OSError:
            continue
    return None
