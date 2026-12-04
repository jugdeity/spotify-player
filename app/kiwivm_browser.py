"""从用户手动登录的 KiwiVM 实例主页读取带宽栏。浏览器使用独立的 Google Chrome 配置。"""
import math
import os
import re
import time
from datetime import date
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import Error, sync_playwright


HOST = "kiwivm.64clouds.com"
LOGIN = f"https://{HOST}/auth-login"
PROFILE = Path(os.environ["LOCALAPPDATA"]) / "TaskbarIsland" / "kiwivm" / "chrome-profile"

# KiwiVM 将标签、重置日期及用量置于同一表格区域，部分版式使用相邻行。
# 在页面内只提取这一栏的三个数值，避免把整个管理面板交给本地服务。
READ_ROW = r"""() => {
    if (!document.body) return null;
    const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
    for (let node; (node = walker.nextNode());) {
        if (!/^\s*Bandwidth\s+usage\s*:\s*$/i.test(node.textContent)) continue;
        let el = node.parentElement;
        if (!el || !el.getClientRects().length) continue;
        const number = "(\\d+(?:,\\d{3})*(?:\\.\\d+)?)";
        const usage = new RegExp(number + "\\s*(?:GB\\s*)?\\/\\s*" + number + "\\s*GB\\b", "i");
        function extract(text) {
            if (text.length > 700) return null;
            const amounts = usage.exec(text);
            const reset = /\bResets\s*:\s*(\d{4}-\d{2}-\d{2})\b/i.exec(text);
            if (!amounts || !reset) return null;
            // 外层表格可能同时包括磁盘或内存的 GB 值。只接受带宽标签自身的统计。
            const rest = text.replace(/Bandwidth\s+usage\s*:/i, "").replace(reset[0], "")
                .replace(amounts[0], "").replace(/\d+(?:\.\d+)?\s*%/g, "").replace(/[\s()[\]|·-]/g, "");
            return rest ? null : [amounts[1], amounts[2], reset[1]];
        }
        for (let depth = 0; el && el !== document.body && depth < 7; depth++, el = el.parentElement) {
            const row = el.innerText || "";
            const data = extract(row);
            if (data) return data;
            if (el.tagName === "TR" && el.nextElementSibling?.tagName === "TR") {
                const next = el.nextElementSibling.innerText || "";
                if (/\bResets\s*:/i.test(next)) {
                    const adjacent = extract(row + "\n" + next);
                    if (adjacent) return adjacent;
                }
            }
        }
    }
    return null;
}"""


def _instance_url(url, veid):
    parsed = urlsplit(url)
    return (parsed.scheme == "https" and parsed.netloc.lower() == HOST
            and parsed.path.startswith(f"/{veid}/"))


def _allowed_shell(url, veid):
    parsed = urlsplit(url)
    return _instance_url(url, veid) or (parsed.scheme == "https" and parsed.netloc.lower() == HOST
                                  and parsed.path in ("/", "/index.php", "/main.php"))


def _snapshot(values):
    if not isinstance(values, list) or len(values) != 3:
        return None
    try:
        used, total = (float(s.replace(",", "")) for s in values[:2])
        reset = date.fromisoformat(values[2])
        if not (math.isfinite(used) and math.isfinite(total) and used >= 0 and total > 0):
            return None
        return used, total, reset.isoformat()
    except (ValueError, TypeError, AttributeError):
        return None


def _page_status(page, veid):
    if not _allowed_shell(page.url, veid):
        return None, page.url.split("?", 1)[0].rstrip("/") == LOGIN
    expired = False
    for frame in page.frames:
        if not _instance_url(frame.url, veid) or urlsplit(frame.url).path.rsplit("/", 1)[-1] not in (
                "main.php", "redirect", "kiwi-main-controls.php"):
            continue
        parent = frame.parent_frame
        while parent and _allowed_shell(parent.url, veid):
            parent = parent.parent_frame
        if parent:
            continue
        try:
            values = _snapshot(frame.evaluate(READ_ROW))
            if values:
                return values, False
            expired |= frame.get_by_text(re.compile(r"^Session Expired$", re.I)).is_visible()
        except Error:  # 登录或主页跳转过程中 frame 可能已被替换。
            continue
    return None, expired


def _navigate(page, url):
    try:
        page.goto(url, wait_until="commit", timeout=8000)
        return True
    except Error:
        return False


def run_browser(veid, on_snapshot, on_status, show_event, stop_event, *, visible):
    """单个线程独占浏览器；后台收到 show_event 时退出，调用方可改以可见模式启动。"""
    try:
        PROFILE.parent.mkdir(parents=True, exist_ok=True)
        with sync_playwright() as pw:
            ctx = pw.chromium.launch_persistent_context(
                str(PROFILE), channel="chrome", headless=not visible,
                accept_downloads=False, timeout=12000,
            )
            try:
                page = ctx.pages[0] if ctx.pages else ctx.new_page()
                if not _navigate(page, f"https://{HOST}/{veid}/main.php"):
                    on_status("error")
                    if not visible:
                        return "error"
                deadline = time.monotonic() + 20
                login_offered = False
                excluded = set(ctx.pages) - {page}
                while not stop_event.is_set():
                    pages = [p for p in ctx.pages if not p.is_closed() and p not in excluded]
                    if not pages:
                        return "closed"
                    if show_event.is_set():
                        if not visible:
                            return "show_requested"
                        show_event.clear()
                        pages[-1].bring_to_front()
                    expired_page = None
                    for candidate in reversed(pages):
                        values, expired = _page_status(candidate, veid)
                        if values:
                            on_snapshot(*values)
                            return "synced"
                        if expired and expired_page is None:
                            expired_page = candidate
                    if expired_page is not None and not login_offered:
                        on_status("unconfigured")
                        if not visible:
                            return "login_required"
                        login_offered = True
                        deadline = float("inf")
                        if _allowed_shell(expired_page.url, veid):
                            _navigate(expired_page, LOGIN)
                    elif time.monotonic() >= deadline:
                        on_status("error")
                        if not visible:
                            return "error"
                        deadline = float("inf")
                    try:
                        pages[-1].wait_for_timeout(500)  # 兼顾浏览器事件和退出请求。
                    except Error:
                        if not ctx.pages or all(p.is_closed() for p in ctx.pages):
                            return "closed"
                return "stopped"
            finally:
                try:
                    ctx.close()
                except Error:
                    pass  # 用户已直接关闭专用浏览器窗口。
    except (OSError, Error):
        if not stop_event.is_set():
            on_status("error")
        return "stopped" if stop_event.is_set() else "error"
