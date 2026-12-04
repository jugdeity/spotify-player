import asyncio
import json
import re
import threading
import time
import winreg
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import RedirectResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles

from . import clash, cover, db, lyric, media, spotify_image_cache, spotify_playlist, v2ray
from . import quota as quota_src
from . import kiwivm
from .spotify_preview import router as spotify_router

app = FastAPI()
app.include_router(spotify_router)
app.include_router(kiwivm.router)
db.init()


_quota_cache = []


def _quota_loop():
    # 后台刷新额度（查进程/请求接口较慢），接口直接返回缓存，面板弹出不再卡顿
    global _quota_cache
    while True:
        try:
            on = quota_src.running()
            _quota_cache = [fetch() or {"key": key, "name": key.capitalize(), "windows": [], "h5": None, "wk": None}
                            for key, fetch in (("claude", quota_src.claude), ("codex", quota_src.codex)) if key in on]
        except Exception:
            pass
        time.sleep(5)


@app.on_event("startup")
def _start():
    clash.start()
    v2ray.start()
    kiwivm.start()
    threading.Thread(target=_quota_loop, daemon=True).start()


@app.on_event("shutdown")
def _stop():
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
    return _quota_cache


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
