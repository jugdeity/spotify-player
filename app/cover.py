"""优先读取 Spotify 本机封面，预加载队列中的下一首；缺图时后台按歌名和歌手查询。"""
import json
import threading
import time
import urllib.parse
import urllib.request

from . import spotify_art, spotify_playlist

_cache = {}      # (title, artist) -> 封面 URL
_retry_at = {}
_pending = set()
_lock = threading.Lock()
revision = 0


def _get(url, headers=None):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0", **(headers or {})})
    return json.loads(urllib.request.urlopen(req, timeout=8).read())


def _qq(title, artist):
    q = urllib.parse.quote(f"{title} {artist}")
    d = _get(f"https://c.y.qq.com/soso/fcgi-bin/client_search_cp?w={q}&format=json&n=5&p=1",
             {"Referer": "https://y.qq.com/"})
    songs = d["data"]["song"]["list"]
    if not songs:
        return ""
    hit = next((s for s in songs if s["songname"].strip().lower() == title.strip().lower()), songs[0])
    mid = hit.get("albummid")
    return f"https://y.gtimg.cn/music/photo_new/T002R300x300M000{mid}.jpg" if mid else ""


def _itunes(title, artist):
    q = urllib.parse.quote(f"{title} {artist}")
    d = _get(f"https://itunes.apple.com/search?term={q}&entity=song&limit=1")
    r = d.get("results") or []
    return r[0]["artworkUrl100"].replace("100x100", "300x300") if r else ""


def _fetch(key):
    global revision
    url = ""
    for fn in (_qq, _itunes):
        try:
            url = fn(*key)
        except Exception:
            url = ""
        if url:
            break
    with _lock:
        if url:
            _cache[key] = url
            _retry_at.pop(key, None)
        else:
            _retry_at[key] = time.monotonic() + 60
        _pending.discard(key)
        revision += 1


def get(title, artist):
    """立即返回已缓存的封面 URL（没有则返回 None 并在后台开始查询）。"""
    key = (title or "", artist or "")
    with _lock:
        if key in _cache:
            return _cache[key] or None
        if key not in _pending and key[0] and time.monotonic() >= _retry_at.get(key, 0):
            _pending.add(key)
            threading.Thread(target=_fetch, args=(key,), daemon=True).start()
    return None


def artwork(title, artist, spotify):
    if spotify:
        image_id = spotify_art.lookup(title, artist)
        if image_id:
            return "/api/cover/spotify/" + image_id, False
    url = get(title, artist)
    with _lock:
        return url or _cache.get((title, artist)) or None, (title, artist) in _pending


_queue_song = None
_queue_checked_for = None
_queue_check_at = 0
_queue_busy = False


def _read_queue():
    global _queue_song, _queue_busy, revision
    try:
        upcoming = spotify_playlist.upcoming_song()
        if upcoming:
            artwork(*upcoming, spotify=True)
        with _lock:
            if upcoming != _queue_song:
                _queue_song = upcoming
                revision += 1
    finally:
        with _lock:
            _queue_busy = False


def preload_next(title, artist):
    global _queue_checked_for, _queue_check_at, _queue_busy
    current = (title, artist)
    now = time.monotonic()
    with _lock:
        if not _queue_busy and (current != _queue_checked_for or now >= _queue_check_at):
            _queue_checked_for, _queue_check_at, _queue_busy = current, now + 4, True
            threading.Thread(target=_read_queue, daemon=True).start()
        song = _queue_song
    if song and song != current:
        url, _ = artwork(*song, spotify=True)
        if url:
            return [url]
    return []
