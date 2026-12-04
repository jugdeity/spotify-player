"""真实额度来源。"""
import ctypes
import json
from ctypes import wintypes
import math
import shutil
import subprocess
import threading
import time
import urllib.request
from datetime import datetime
from pathlib import Path

_codex_cache = {"t": None, "v": None}
CLAUDE_CRED = Path.home() / ".claude" / ".credentials.json"
_LAST = Path(__file__).with_name("claude_last.json")  # 上次成功的额度，重启后限流/断网时先用它
try:
    _claude_cache = {"t": 0, "v": json.loads(_LAST.read_text(encoding="utf-8"))}
except Exception:
    _claude_cache = {"t": 0, "v": None}
_TOKEN_URL = "https://platform.claude.com/v1/oauth/token"
_CLIENT_ID = "9d1c250a-e61b-44d9-88ed-5944d1962f5e"  # Claude Code 的 OAuth 客户端


def _read_cred():
    return json.loads(CLAUDE_CRED.read_text(encoding="utf-8"))


def _refresh_token():
    """访问令牌过期时用 refresh token 续期并写回凭据文件，这样不必再手动 /login。
    先重读文件：若 Claude Code 已经自己续过期就直接用，避免两边同时轮换 refresh token。"""
    cred = _read_cred()
    o = cred["claudeAiOauth"]
    if o["expiresAt"] / 1000 - time.time() > 120:
        return o["accessToken"]
    body = json.dumps({"grant_type": "refresh_token", "refresh_token": o["refreshToken"], "client_id": _CLIENT_ID}).encode()
    req = urllib.request.Request(_TOKEN_URL, data=body, headers={"Content-Type": "application/json"})
    r = json.loads(urllib.request.urlopen(req, timeout=15).read())
    o["accessToken"] = r["access_token"]
    o["refreshToken"] = r.get("refresh_token", o["refreshToken"])
    o["expiresAt"] = int((time.time() + r["expires_in"]) * 1000)
    tmp = CLAUDE_CRED.with_suffix(".tmp")
    tmp.write_text(json.dumps(cred), encoding="utf-8")
    tmp.replace(CLAUDE_CRED)  # 原子替换，立即落盘
    return o["accessToken"]


def claude():
    """用 Claude Code 的 OAuth 令牌查询订阅用量（5 小时 + 每周），缓存 60 秒。"""
    now = time.time()
    if now - _claude_cache["t"] < 60:
        return _quota_view("claude", _claude_cache["v"], now)
    _claude_cache["t"] = now
    try:
        token = _refresh_token()
        req = urllib.request.Request("https://api.anthropic.com/api/oauth/usage", headers={
            "Authorization": f"Bearer {token}", "anthropic-beta": "oauth-2025-04-20"})
        d = json.loads(urllib.request.urlopen(req, timeout=10).read())
        windows = []
        for field, minutes in (("five_hour", 300), ("seven_day", 10080)):
            data = d.get(field) or {}
            if data.get("utilization") is not None:
                reset = data.get("resets_at")
                windows.append({"used": round(data["utilization"]), "window_minutes": minutes,
                                "resets_at": datetime.fromisoformat(reset.replace("Z", "+00:00")).timestamp() if reset else None})
    except Exception as e:
        Path(__file__).with_name("quota_err.log").write_text(time.ctime() + " " + repr(e) + "\n", encoding="utf-8")
        return _quota_view("claude", _claude_cache["v"], now)
    snapshot = {"updated_at": now, "windows": windows}
    _claude_cache["v"] = snapshot
    try:
        _LAST.write_text(json.dumps(snapshot, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass
    return _quota_view("claude", snapshot, now)


# 每个 agent 对应的进程名（不区分大小写，精确匹配）
PROCS = {"claude": {"claude"}, "codex": {"codex"}, "clash": {"clash-verge", "verge-mihomo", "verge-mihomo-alpha", "mihomo", "clash", "clash-win64", "clash-meta"}}
# 网页版 agent：按浏览器窗口标题识别（只能识别各窗口当前显示的标签页）
TITLES = {}  # 例：{"xxx": "Xxx"}，窗口标题以此开头即视为在用


def _window_titles():
    u = ctypes.windll.user32
    titles = []

    @ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)
    def cb(h, _):
        if u.IsWindowVisible(h):
            buf = ctypes.create_unicode_buffer(512)
            u.GetWindowTextW(h, buf, 512)
            titles.append(buf.value)
        return True

    u.EnumWindows(cb, 0)
    return titles


def running():
    """返回当前正在使用的 agent key 集合。"""
    out = subprocess.run(["tasklist", "/fo", "csv", "/nh"], capture_output=True, text=True,
                         creationflags=subprocess.CREATE_NO_WINDOW).stdout
    names = {line.split('","')[0].strip('"').lower().removesuffix(".exe") for line in out.splitlines() if line}
    on = {k for k, ps in PROCS.items() if names & ps}
    titles = _window_titles()
    on |= {k for k, t in TITLES.items() if any(x.startswith(t + " ") for x in titles)}
    return on


def _window_label(minutes):
    if not minutes:
        return "订阅额度"
    if minutes == 10080:
        return "周额度"
    if minutes % 1440 == 0:
        return f"{minutes // 1440}天"
    if minutes % 60 == 0:
        return f"{minutes // 60}小时"
    return f"{minutes}分钟"


def _quota_view(key, snapshot, now):
    # 旧版缓存只有预先计算的倒计时，无法据此还原订阅方给出的重置时间。
    if not snapshot or "windows" not in snapshot:
        return None
    rows = []
    for window in snapshot["windows"]:
        reset = window["resets_at"]
        if reset is not None and reset <= now:
            continue  # 上一周期结束不等于已获取下一周期的使用量。
        left = "重置时间待公布"
        if reset is not None:
            minutes = math.ceil((reset - now) / 60)
            days, minutes = divmod(minutes, 1440)
            hours, minutes = divmod(minutes, 60)
            left = (f"{days}天{hours}小时" if days else f"{hours}小时{minutes}分" if hours else f"{minutes}分") + "后重置"
        rows.append({**window, "label": _window_label(window["window_minutes"]), "left": left})
    return {"key": key, "name": key.capitalize(), "updated_at": snapshot["updated_at"], "windows": rows,
            "used": rows[0]["used"] if rows else None,
            "reset": "；".join(f"{w['label']} {w['used']}%，{w['left']}" for w in rows),
            "h5": next((w for w in rows if w["window_minutes"] == 300), None),
            "wk": next((w for w in rows if w["window_minutes"] == 10080), None)}


def _read_codex_limits():
    """通过 Codex 自己的当前登录态读取额度。进程只处理这一项只读请求。"""
    exe = shutil.which("codex.exe") or str(Path.home() / "AppData/Local/Programs/OpenAI/Codex/bin/codex.exe")
    with subprocess.Popen([exe, "app-server", "--stdio"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, text=True, encoding="utf-8", creationflags=subprocess.CREATE_NO_WINDOW) as proc:
        timeout = threading.Timer(15, proc.kill)
        timeout.start()
        try:
            def send(msg):
                proc.stdin.write(json.dumps(msg) + "\n")
                proc.stdin.flush()

            send({"id": 1, "method": "initialize", "params": {"clientInfo": {"name": "taskbar-island", "version": "1"}}})
            for line in proc.stdout:
                reply = json.loads(line)
                if reply.get("id") not in (1, 2):
                    continue
                if "error" in reply:
                    return None
                if reply["id"] == 1:
                    send({"method": "initialized"})
                    send({"id": 2, "method": "account/rateLimits/read", "params": {}})
                else:
                    return reply.get("result")
        finally:
            proc.stdin.close()
            try:
                proc.wait(timeout=1)
            except subprocess.TimeoutExpired:
                proc.kill()
            timeout.cancel()
    return None


def _codex_windows(result):
    if not result:
        return []
    by_id = result.get("rateLimitsByLimitId") or {}
    limits = by_id.get("codex")
    if limits is None:
        limits = result.get("rateLimits") or {}
        if by_id and limits.get("limitId") != "codex":
            return []  # 只有模型专属额度时，不把未标明归属的默认值充作账户额度。
    if limits.get("limitId") not in (None, "codex"):
        return []
    windows = []
    for field in ("primary", "secondary"):
        window = limits.get(field) or {}
        used = window.get("usedPercent")
        if used is None:
            continue
        windows.append({"used": round(used), "window_minutes": window.get("windowDurationMins"),
                        "resets_at": window.get("resetsAt")})
    return windows


def codex():
    now = time.time()
    if _codex_cache["t"] is None or now - _codex_cache["t"] >= 60:
        _codex_cache["t"] = now
        try:
            windows = _codex_windows(_read_codex_limits())
        except (OSError, ValueError, subprocess.SubprocessError):
            windows = []
        _codex_cache["v"] = {"updated_at": now, "windows": windows} if windows else None
    return _quota_view("codex", _codex_cache["v"], time.time())
