import asyncio
import json
import re
import threading
import winreg
from contextlib import nullcontext
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import RedirectResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles

from . import antigravity_desktop, clash, cover, db, lyric, media, spotify_image_cache, spotify_playlist, v2ray
from . import quota as quota_src
from . import kiwivm
from .spotify_preview import router as spotify_router

app = FastAPI()
app.include_router(spotify_router)
app.include_router(kiwivm.router)
db.init()


_QUOTA_KEYS = ("claude", "codex", "antigravity")
_AGY_WAITING = {"key": "antigravity", "name": "Antigravity", "groups": [], "windows": [],
                "h5": None, "wk": None, "updated_at": None, "status": "desktop_waiting"}
_quota_cache = {}


def _refresh_quota(key):
    if key == "antigravity":
        try:
            card = antigravity_desktop.card()
        except Exception:
            card = {**_AGY_WAITING, "status": "desktop_error"}
        if card["status"] != "ok":
            cli = quota_src.antigravity()
            if (cli["status"] == "ok" or not card["groups"]
                    or (cli["groups"] and cli["updated_at"] > card["updated_at"])):
                card = cli
            else:
                card = {**card, "status": cli["status"]}
        _quota_cache[key] = card
        return
    if key not in quota_src.running():
        _quota_cache.pop(key, None)
        return
    try:
        card = getattr(quota_src, key)()
    except Exception:
        card = None
    _quota_cache[key] = card or {"key": key, "name": key.capitalize(), "windows": [], "h5": None, "wk": None}


def _quota_loop(key, stop):
    # 各来源独立更新。一个 CLI 等待网络时，另外两张卡仍可发布新读数。
    # Windows UIA 在每次重新初始化 COM 后，可能留下失效窗口的句柄。
    apartment = antigravity_desktop.com_apartment() if key == "antigravity" else nullcontext()
    with apartment:
        while not stop.is_set():
            try:
                _refresh_quota(key)
            except Exception:
                pass  # 暂时读不到进程列表时保留现有卡片。
            stop.wait(5)


@app.on_event("startup")
def _start():
    clash.start()
    v2ray.start()
    kiwivm.start()
    app.state.quota_stop = threading.Event()
    for key in _QUOTA_KEYS:
        threading.Thread(target=_quota_loop, args=(key, app.state.quota_stop), daemon=True).start()


@app.on_event("shutdown")
def _stop():
    app.state.quota_stop.set()
    kiwivm.stop()


async def _track_with_cover():
    m = await media.info()
    if m:
        is_spotify = "spotify" in (m.get("app") or "").lower()
        m["cover"], m["cover_pending"] = cover.artwork(m["title"], m["artist"], is_spotify)
    return m


@app.get("/api/media")
async def get_media():
    m = await _track_with_cover()
    if m:
        is_spotify = "spotify" in (m.get("app") or "").lower()
        if is_spotify:
            m["preload_covers"] = cover.preload_next(m["title"], m["artist"])
        m["playlist_member"] = None
        if is_spotify and m.get("title") and m.get("artist"):
            m["playlist_member"] = await asyncio.to_thread(spotify_playlist.current_membership, m["title"], m["artist"])
        m["liked"] = db.is_liked(m["title"], m["artist"])
        m["lyric"], m["lyric_dur"], m["lyric_at"] = lyric.current(m["title"], m["artist"], m["playing"], m.get("pos"))
    return m


@app.get("/api/cover/spotify/{image_id}")
def spotify_cover(image_id: str):
    if not re.fullmatch(r"[0-9a-f]{40}", image_id):
        raise HTTPException(404)
    image = spotify_image_cache.read_image(image_id)
    if image:
        content, mime = image
        return Response(content, media_type=mime, headers={"Cache-Control": "public, max-age=31536000, immutable"})
    return RedirectResponse("https://i.scdn.co/image/" + image_id)


@app.get("/api/media/events")
async def media_events():
    async def changes():
        last = None
        while True:
            state = (media.spotify_window_caption(), cover.revision)
            if state != last:
                # 先发曲目和封面，歌单与歌词仍由完整接口核对。
                song = await _track_with_cover() if last is not None else None
                yield "event: change\ndata: " + json.dumps(song, ensure_ascii=False) + "\n\n"
                last = state
            await asyncio.sleep(.032)
    return StreamingResponse(changes(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"})


@app.post("/api/media/{action}")
async def control(action: str):
    if action not in ("toggle", "next", "prev"):
        raise HTTPException(400)
    return {"ok": await media.control(action)}


@app.get("/api/theme")
def theme():
    # 任务栏跟随“Windows 模式”(SystemUsesLightTheme)，所以读这一项
    key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize")
    try:
        light = winreg.QueryValueEx(key, "SystemUsesLightTheme")[0] == 1
    except OSError:
        light = False
    return {"light": light}


@app.get("/api/volume")
async def get_volume():
    return media.volume()


@app.post("/api/volume")
async def set_volume(delta: int = 0, mute: bool = False, level: int | None = None):
    return media.volume(delta=delta or None, mute=mute, level=level)


@app.post("/api/like")
async def like():
    m = await media.info()
    if not m:
        raise HTTPException(404)
    return {"liked": db.toggle_like(m["title"], m["artist"])}


@app.get("/api/quota")
def quota():
    cards = _quota_cache.copy()
    cards.setdefault("antigravity", _AGY_WAITING)
    return [cards[key] for key in _QUOTA_KEYS if key in cards]


@app.get("/api/clash")
def clash_stats():
    return clash.stats()


@app.get("/api/v2ray")
def v2ray_stats():
    return v2ray.stats()


@app.get("/api/haze")
def get_haze():
    return {"haze": int(db.get_setting("haze") or 45)}


@app.post("/api/haze")
def set_haze(v: int):
    db.set_setting("haze", max(0, min(100, v)))
    return get_haze()


@app.get("/api/card")
def get_card():
    v = db.get_setting("card")
    return {"card": 55 if v is None else int(v)}


@app.post("/api/card")
def set_card(v: int):
    db.set_setting("card", max(0, min(100, v)))
    return get_card()


app.mount("/", StaticFiles(directory=Path(__file__).parent.parent / "static", html=True))
