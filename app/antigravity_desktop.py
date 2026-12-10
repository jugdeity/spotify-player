"""读取已打开的 Antigravity 模型额度设置页。"""

import os
import re
import time
from contextlib import contextmanager
from pathlib import Path

import comtypes
import psutil
import win32gui
import win32process
from comtypes.client import CreateObject, GetModule

from .quota import _quota_view


_GROUPS = ("Gemini Models", "Claude and GPT models")
_PERIODS = {"Weekly Limit Remaining": 10080, "Five Hour Limit Remaining": 300}
_UNITS = {"day": 86400, "hour": 3600, "minute": 60, "second": 1}
_snapshot = []
_read_at = None


def _desktop_window():
    pids = {proc.pid for proc in psutil.process_iter(["name"])
            if (proc.info["name"] or "").lower() == "antigravity.exe"}
    windows = []

    def visit(hwnd, _):
        if (win32gui.IsWindowVisible(hwnd) and win32gui.GetWindowText(hwnd) == "Antigravity"
                and win32process.GetWindowThreadProcessId(hwnd)[1] in pids):
            windows.append(hwnd)
        return True

    if pids:
        win32gui.EnumWindows(visit, None)
    return next(iter(windows), None)


@contextmanager
def com_apartment():
    """在额度线程的整个轮询期间复用同一个 COM apartment。"""
    comtypes.CoInitializeEx(comtypes.COINIT_MULTITHREADED)
    try:
        yield
    finally:
        comtypes.CoUninitialize()


def _settings_text(hwnd):
    api = GetModule(str(Path(os.environ["WINDIR"]) / "System32" / "UIAutomationCore.dll"))
    automation = CreateObject(api.CUIAutomation, interface=api.IUIAutomation)
    root = automation.ElementFromHandle(hwnd)
    dialog = root.FindFirst(api.TreeScope_Descendants, automation.CreateAndCondition(
        automation.CreatePropertyCondition(api.UIA_ControlTypePropertyId, api.UIA_WindowControlTypeId),
        automation.CreatePropertyCondition(api.UIA_NamePropertyId, "Settings"),
    ))
    if not dialog:
        return []
    cache = automation.CreateCacheRequest()
    cache.AddProperty(api.UIA_NamePropertyId)
    elements = dialog.FindAllBuildCache(api.TreeScope_Descendants, automation.CreatePropertyCondition(
        api.UIA_ControlTypePropertyId, api.UIA_TextControlTypeId), cache)
    return [elements.GetElement(i).CachedName for i in range(elements.Length)]


def _parse_groups(texts, now, previous):
    prior_rows = {(group["name"], row["window_minutes"]): row
                  for group in previous for row in group["windows"]}
    groups = []
    group = None
    period = None
    countdown = ""
    for text in texts:
        text = text.strip()
        if text in _GROUPS:
            group = {"name": text, "windows": []}
            groups.append(group)
            period = None
        elif group is not None and text in _PERIODS:
            period, countdown = _PERIODS[text], ""
        elif period and "fully refresh in " in text:
            countdown = text.split("fully refresh in ", 1)[1]
        elif period and re.fullmatch(r"(?:100|\d{1,2})%", text):
            used = 100 - int(text[:-1])
            prior = prior_rows.get((group["name"], period), {})
            seconds = sum(int(n) * _UNITS[unit] for n, unit in
                          re.findall(r"(\d+)\s+(day|hour|minute|second)s?\b", countdown))
            # 相同倒计时来自同一份读数，重复读页面时保留原估算的重置时刻。
            reset = now + seconds if seconds else None
            if prior.get("source_countdown") == countdown and prior.get("used") == used:
                reset = prior["resets_at"]
            group["windows"].append({"used": used, "window_minutes": period, "resets_at": reset,
                                     "reset_estimated": reset is not None, "source_countdown": countdown})
            period = None
    for group in groups:
        group["windows"].sort(key=lambda row: row["window_minutes"])
    return [group for group in groups if group["windows"]]


def card():
    global _snapshot, _read_at
    now = time.time()
    status = "desktop_closed"
    try:
        hwnd = _desktop_window()
        if hwnd:
            status = "desktop_waiting"
            groups = _parse_groups(_settings_text(hwnd), now, _snapshot)
            if groups:
                _snapshot, _read_at, status = groups, now, "ok"
    except (comtypes.COMError, OSError, win32gui.error):
        status = "desktop_error"
    groups = []
    for group in _snapshot:
        windows = [{key: value for key, value in row.items() if key != "source_countdown"}
                   for row in group["windows"]]
        view = _quota_view("antigravity", {"windows": windows, "updated_at": _read_at}, now)
        if view["windows"]:
            groups.append({"name": group["name"], "windows": view["windows"]})
    if status == "ok" and not groups:
        status = "desktop_waiting"
    return {"key": "antigravity", "name": "Antigravity", "groups": groups,
            "windows": groups[0]["windows"] if groups else [], "updated_at": _read_at,
            "status": status, "source": "desktop"}
