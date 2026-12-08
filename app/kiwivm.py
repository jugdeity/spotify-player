"""KiwiVM API 读数；任务栏刷新时只读取最近的快照。"""
import json
import math
import os
import tempfile
import threading
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from fastapi import APIRouter, Depends
from fastapi.responses import FileResponse

from .spotify_preview import local_action
from . import kiwivm_api


DATA_DIR = Path(os.environ["LOCALAPPDATA"]) / "TaskbarIsland" / "kiwivm"
BEIJING = timezone(timedelta(hours=8))
router = APIRouter()
_lock = threading.RLock()
_wake = threading.Event()
_shutdown = threading.Event()
_worker = None
_snapshot = None
RETRY_SECONDS = 900


def _beijing_now():
    return datetime.now(BEIJING)


def _synced_today(row, today):
    return bool(row and datetime.fromtimestamp(row["updated_at"], BEIJING).date() == today)



def _numbers(used, total, reset):
    used, total = float(used), float(total)
    if not math.isfinite(used) or not math.isfinite(total) or used < 0 or total <= 0:
        raise ValueError("无效的流量读数")
    return {"used_gb": used, "total_gb": total, "reset_date": date.fromisoformat(reset).isoformat()}


def _load(veid):
    try:
        row = json.loads((DATA_DIR / f"{veid}-usage.json").read_text(encoding="utf-8"))
        stamp = float(row["updated_at"])
        if row["veid"] == veid and 0 < stamp <= time.time() + 60:
            return {**_numbers(row["used_gb"], row["total_gb"], row["reset_date"]), "updated_at": stamp}
    except (OSError, ValueError, TypeError, KeyError):
        pass
    return None


def _configured_veid():
    try:
        veid = (DATA_DIR / "veid.txt").read_text(encoding="utf-8-sig").strip()
    except FileNotFoundError:
        # 旧版没有配置文件，可从唯一一份有效的用量缓存恢复实例编号。
        try:
            ids = [p.name.removesuffix("-usage.json") for p in DATA_DIR.glob("*-usage.json")]
        except OSError:
            return None
        ids = [i for i in ids if i.isascii() and i.isdecimal()]
        return ids[0] if len(ids) == 1 and _load(ids[0]) else None
    except (OSError, UnicodeError):
        return None
    return veid if veid.isascii() and veid.isdecimal() else None


VEID = _configured_veid()
_state = "unconfigured" if VEID else "missing_instance"


def _received(used_gb, total_gb, reset_date):
    global _snapshot, _state
    snapshot = {**_numbers(used_gb, total_gb, reset_date), "updated_at": time.time()}
    with _lock:
        _snapshot, _state = snapshot, "ok"
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=DATA_DIR, delete=False) as f:
            json.dump({"veid": VEID, **snapshot}, f)
        try:
            os.replace(f.name, DATA_DIR / f"{VEID}-usage.json")
        finally:
            Path(f.name).unlink(missing_ok=True)
    except OSError:
        pass  # 已取得的读数仍可在本次运行中展示。


def _report(state):
    global _state
    with _lock:
        _state = state


def stats():
    with _lock:
        row = dict(_snapshot or {})
        state = _state
    has_api = bool(VEID and _api_key())
    if VEID and not has_api:
        state = "api_missing"
    elif row and state == "ok" and not _synced_today(row, _beijing_now().date()):
        state = "stale"
    return {"used_gb": None, "total_gb": None, "reset_date": None, "updated_at": None,
            **row, "status": state, "login_window_open": False, "needs_login": False, "api_configured": has_api}


def _api_key():
    try:
        return kiwivm_api.read_key(VEID)
    except (OSError, ValueError, kiwivm_api.pywintypes.error):
        return None


def _loop():
    retry_at = None
    while not _shutdown.is_set():
        now = _beijing_now()
        today = now.date()
        with _lock:
            manual = _wake.is_set()
            _wake.clear()
        key = _api_key()
        due = not _synced_today(_snapshot, today) if retry_at is None else time.monotonic() >= retry_at
        if key and (manual or due):
            try:
                values = kiwivm_api.fetch_quota(VEID, key)
                if not _shutdown.is_set():
                    _received(*values)
                retry_at = None
            except kiwivm_api.QuotaError:
                _report("error")
                retry_at = time.monotonic() + RETRY_SECONDS
        else:
            midnight = now.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
            # Wait until Beijing midnight, or recheck within one minute after system wake.
            _wake.wait(max(0.05, min(60, (midnight - now).total_seconds())))


def start():
    global _worker, _snapshot, _state
    with _lock:
        if not VEID or (_worker and _worker.is_alive()):
            return
        _snapshot = _load(VEID)
        _state = ("ok" if _synced_today(_snapshot, _beijing_now().date())
                  else "stale" if _snapshot else "unconfigured")
        _wake.clear()
        _shutdown.clear()
        _worker = threading.Thread(target=_loop, name="KiwiVM usage", daemon=True)
        _worker.start()


def connect():
    with _lock:
        if not VEID or not _api_key():
            return False
        start()
        _wake.set()
    return True


def stop():
    _shutdown.set()
    _wake.set()
    if _worker and _worker is not threading.current_thread():
        _worker.join(timeout=6)


@router.get("/kiwivm-setup")
def setup():
    return FileResponse(Path(__file__).resolve().parent.parent / "static" / "kiwivm-setup.html", media_type="text/html")


@router.get("/api/kiwivm/status")
def status():
    return stats()


@router.post("/api/kiwivm/connect", dependencies=[Depends(local_action)])
def login():
    return {"requested": connect()}
