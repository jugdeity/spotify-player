"""双击在浏览器中打开真实歌单预览。已有实例时复用同一地址。"""
import json
import socket
import sys
import threading
import urllib.request
import webbrowser

import uvicorn
from fastapi import FastAPI
from starlette.middleware.trustedhost import TrustedHostMiddleware

from app.spotify_preview import preview, router


PORT = 18765
URL = f"http://127.0.0.1:{PORT}"
app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])
app.include_router(router)
app.add_api_route("/", preview)


@app.get("/health")
def health():
    return {"app": "taskbar-island-spotify-preview"}


if __name__ == "__main__":
    with socket.socket() as listener:
        try:
            listener.bind(("127.0.0.1", PORT))
        except OSError:
            with urllib.request.urlopen(URL + "/health", timeout=2) as response:
                if json.load(response) != health():
                    raise RuntimeError("预览端口已被其他程序占用")
            if "--serve" not in sys.argv:
                webbrowser.open(URL)
        else:
            if "--serve" not in sys.argv:
                threading.Timer(.65, webbrowser.open, args=(URL,)).start()
            server = uvicorn.Server(uvicorn.Config(app, log_config=None, access_log=False))
            server.run(sockets=[listener])
