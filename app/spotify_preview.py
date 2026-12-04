import asyncio
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from . import media, spotify_playlist


router = APIRouter()
PREVIEW = Path(__file__).resolve().parent.parent / "液态玻璃按钮预览.html"


def local_action(request: Request):
    origin = request.headers.get("origin")
    if (request.url.hostname not in ("127.0.0.1", "localhost")
            or request.headers.get("x-island-action") != "1"
            or (origin and origin != str(request.base_url).rstrip("/"))):
        raise HTTPException(403, "请从本机播放器预览操作。")


class Song(BaseModel):
    title: str = Field(min_length=1, max_length=512)
    artist: str = Field(min_length=1, max_length=768)


@router.get("/spotify-preview")
def preview():
    return FileResponse(PREVIEW, media_type="text/html", headers={"Cache-Control": "no-store"})


@router.get("/static/spotify-buttons.{extension}")
def button_asset(extension: Literal["css", "js"]):
    return FileResponse(PREVIEW.parent / "static" / f"spotify-buttons.{extension}")


@router.get("/api/spotify/current")
async def current():
    song = await media._spotify()
    member = await asyncio.to_thread(spotify_playlist.current_membership, song["title"], song["artist"]) if song else None
    return {"playlist": spotify_playlist.PLAYLIST, "song": song,
            "playlist_member": member, "confirmed": member is True}


@router.post("/api/spotify/add", dependencies=[Depends(local_action)])
async def add(song: Song):
    current_song = await media._spotify()
    if not current_song or (song.title, song.artist) != (current_song["title"], current_song["artist"]):
        raise HTTPException(409, "当前播放的歌曲已变更，请看清曲名后再点加号。")
    try:
        state = await asyncio.to_thread(spotify_playlist.add_current, song.title, song.artist)
    except spotify_playlist.PlaylistError as exc:
        raise HTTPException(409, str(exc)) from exc
    return {"state": state, "playlist": spotify_playlist.PLAYLIST, "title": song.title, "artist": song.artist}


@router.post("/api/spotify/control/{action}", dependencies=[Depends(local_action)])
async def control(action: Literal["prev", "toggle", "next"]):
    session = await media._spotify_session()
    if action == "toggle":
        ok = await media.toggle_spotify(session)
    elif action == "next":
        ok = await media.next_spotify(session)
    elif not session:
        raise HTTPException(409, "请先在 Spotify 桌面客户端播放一首歌。")
    else:
        ok = await media._wait(session.try_skip_previous_async())
    if not ok:
        raise HTTPException(409, "未确认切到下一首" if action == "next" else "Spotify 暂时没有接受这个播放指令。")
    return {"ok": True}
