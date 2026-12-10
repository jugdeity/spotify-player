"""通过 Spotify 桌面客户端控制播放和添加歌单曲目。"""
import ctypes
from functools import lru_cache
import json
import os
from pathlib import Path
import re
import tempfile
import threading
import time
import unicodedata
from urllib.parse import parse_qs, urlsplit
from urllib.request import urlopen

import comtypes
from comtypes.client import CreateObject, GetModule
import psutil
import pywintypes
import win32con
import win32file
import win32gui
import win32process


PLAYLIST = "Jugdeity"
PLAYLIST_ID = "3wn6q9nTrCaP0Cxa45qIG7"
_ALPHABET = "0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ"
ADD_MENU = ("加入歌单", "添加到歌单", "加入播放清單", "新增至播放清單", "Add to playlist", "Add to Playlist")
PLAY_BAR = ("当前播放栏", "現正播放列", "Now playing bar", "Now Playing Bar")
_lock = threading.Lock()
_receipt = None
_lookup_lock = threading.Lock()
_last_lookup = (None, 0)


class PlaylistError(Exception):
    """可以直接在加号旁显示的客户端反馈。"""


def _norm(value):
    return unicodedata.normalize("NFKC", value).strip().casefold()


def _artist_names(value):
    return re.sub(r"\s+(?:&|and|feat\.?|ft\.?)\s+|[\s,，、;；]+", "", _norm(value))


def _varint(data, offset):
    number = 0
    for shift in range(0, 64, 7):
        digit = data[offset]
        offset += 1
        number |= (digit & 127) << shift
        if digit < 128:
            return number, offset
    raise ValueError("invalid varint")


def _bytes_field(data, number):
    offset = 0
    while offset < len(data):
        tag, offset = _varint(data, offset)
        wire = tag & 7
        if wire == 2:
            size, offset = _varint(data, offset)
            end = offset + size
            if end > len(data):
                raise ValueError("truncated protobuf")
            if tag >> 3 == number:
                return data[offset:end]
            offset = end
        elif wire == 0:
            _, offset = _varint(data, offset)
        elif wire in (1, 5):
            offset += 8 if wire == 1 else 4
        else:
            raise ValueError("unsupported protobuf wire type")
    raise ValueError("no current track")


def _track_id(data):
    # Spotify 播放状态中的当前项目；其它字段还可含历史和队列里的 track URI。
    for field in (3, 2, 2):
        data = _bytes_field(data, field)
    match = re.fullmatch(rb"spotify:track:([0-9a-zA-Z]{22})", data)
    return match[1].decode("ascii") if match else None


def _spotify_id(gid):
    n = int.from_bytes(gid, "big")
    digits = []
    while n:
        n, digit = divmod(n, 62)
        digits.append(_ALPHABET[digit])
    return "".join(reversed(digits)).rjust(22, "0")


def _playlist_ids(data):
    # 只接受精确 URI、条目数和所有条目边界均吻合的完整下载清单。
    header = b"\x27spotify:playlist:" + PLAYLIST_ID.encode("ascii") + b"\x09\x09_playlist\x0d"
    start = data.find(header)
    if start < 0 or data.find(header, start + 1) >= 0:
        return None
    count_tag, offset = _varint(data, start + len(header))
    count = count_tag >> 3
    if count_tag & 7 != 4 or count > 10000 or offset + count * 21 >= len(data):
        return None
    items = set()
    for _ in range(count):
        record = data[offset:offset + 21]
        if record[:2] != b"\x01\x10" or record[18:] != b"\x10\x00x":
            return None
        items.add(_spotify_id(record[2:18]))
        offset += 21
    if data[offset] != 8:
        return None
    return items


@lru_cache(maxsize=2)
def _active_profile(users, tick):
    # 只看客户端现正占用的日志文件句柄。历史账号常常也留有下载清单。
    active = []
    for profile in users.glob("*-user"):
        for logfile in (profile / "primary.ldb").glob("*.log"):
            try:
                handle = win32file.CreateFile(str(logfile), win32con.GENERIC_READ, 7, None, win32con.OPEN_EXISTING, 0, None)
            except pywintypes.error as exc:
                if getattr(exc, "winerror", None) == 32:
                    active.append(profile)
                    break
            else:
                handle.Close()
    return active[0] if len(active) == 1 else None


@lru_cache(maxsize=4)
def _disk_items(path, version):
    if version[1] > 32 * 1024 * 1024:
        return None
    return _playlist_ids(path.read_bytes())


@lru_cache(maxsize=2)
def _catalog(path, version):
    if version[1] > 16 * 1024 * 1024:
        return {}
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict):
        return {}
    return {k: v for k, v in data.items() if isinstance(v, list) and len(v) == 2
            and isinstance(v[0], str) and isinstance(v[1], list) and v[1] and all(isinstance(a, str) for a in v[1])}


def _version(path):
    stat = path.stat()
    return stat.st_mtime_ns, stat.st_size


def _same_song(title, artist, entry):
    name, artists = entry
    return _norm(name) == _norm(title) and _artist_names(artist) in (_artist_names(", ".join(artists)), _artist_names(artists[0]))


def _remember(path, track, entry):
    # 每个 ID 独立、原子写入，两份播放器同时学习同一首歌也不会覆盖其它记录。
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as f:
            json.dump({track: entry}, f, ensure_ascii=False)
        try:
            os.replace(f.name, path)
        finally:
            Path(f.name).unlink(missing_ok=True)
    except OSError:
        pass


def _learn_public_track(path, track):
    """未知曲目的元数据从 Spotify 的公开嵌入页按需学习，不访问用户账户。"""
    global _last_lookup
    if not _lookup_lock.acquire(blocking=False):
        return
    if _last_lookup[0] == track and time.monotonic() - _last_lookup[1] < 60:
        _lookup_lock.release()
        return
    _last_lookup = (track, time.monotonic())

    def read():
        try:
            with urlopen("https://open.spotify.com/embed/track/" + track, timeout=4) as response:
                html = response.read(256 * 1024).decode("utf-8")
            script = re.search(r'<script\b[^>]*\bid="__NEXT_DATA__"[^>]*>([^<]+)</script>', html)
            if script:
                item = json.loads(script[1])["props"]["pageProps"]["state"]["data"]["entity"]
                artists = [a["name"] for a in item["artists"]]
                if item.get("uri") == "spotify:track:" + track and isinstance(item["name"], str) and artists and all(isinstance(a, str) for a in artists):
                    _remember(path, track, [item["name"], artists])
        except (OSError, ValueError, KeyError, TypeError):
            pass
        finally:
            _lookup_lock.release()

    threading.Thread(target=read, daemon=True).start()


def _source():
    local = Path(os.environ["LOCALAPPDATA"])
    tick = int(time.monotonic() // 5)
    profile = _active_profile(local / "Spotify" / "Users", tick)
    if not profile:
        return None
    path = profile / "offline_lists.bnk"
    version = _version(path)
    items = _disk_items(path, version)
    track = _track_id((profile / "list_player_mft_state").read_bytes())
    if items is not None and track:
        return track, items, (path, version)
    return None


@lru_cache(maxsize=16)
def _panel_track(title, artist, tick):
    """只读当前播放侧栏里的真实曲目链接，不唤醒窗口，不打开歌单选择器。"""
    comtypes.CoInitialize()
    try:
        w = SpotifyWindow(_spotify_window())
        if not w.song_link(title, artist):
            return None
        group = w.one(w.root, w.u.UIA_GroupControlTypeId, ("“当前播放”视图", "Now playing view", "現正播放檢視畫面"))
        if not group:
            return None
        links = w.find(group, w.u.UIA_HyperlinkControlTypeId)
        if not links:
            return None
        url = str(links[0].GetCurrentPropertyValue(w.u.UIA_ValueValuePropertyId) or "")
        uri = parse_qs(urlsplit(url).query).get("uri", [""])[0]
        m = re.fullmatch(r"spotify:track:([0-9A-Za-z]{22})", uri)
        return m[1] if m else None
    except (PlaylistError, comtypes.COMError, OSError, pywintypes.error):
        return None
    finally:
        comtypes.CoUninitialize()


def current_membership(title, artist):
    """True/False 为已核实，None 为没有当前可用的数据。仅从 Spotify 离线清单判定成员。"""
    if not title or not artist:
        return None
    try:
        source = _source()
        if not source:
            return None
        track, items, signature = source
        receipt = _receipt
        if (receipt and receipt[:2] == (title, artist) and receipt[2] in ("added", "exists")
                and receipt[4] == (track, signature) and time.monotonic() - receipt[3] < 12):
            return True  # 刚刚经过原生复选框确认；一旦下载清单发生更新便改读其新版本。
        folder = Path(os.environ["LOCALAPPDATA"]) / "TaskbarIsland"
        ref = folder / "spotify-track-names.json"
        try:
            names = _catalog(ref, _version(ref))
        except (ValueError, OSError, UnicodeError):
            names = {}
        entry = names.get(track)
        if entry and _same_song(title, artist, entry):
            return track in items
        if track not in items and items <= names.keys() and not any(_same_song(title, artist, names[i]) for i in items):
            return False
        learned_path = folder / "spotify-track-names.d" / (track + ".json")
        try:
            learned = _catalog(learned_path, _version(learned_path)).get(track)
        except (OSError, ValueError):
            learned = None
        if learned and _same_song(title, artist, learned):
            return track in items
        if _panel_track(title, artist, int(time.monotonic() // 5)) == track:
            if not learned:
                _remember(learned_path, track, [title, [artist]])
            return track in items
        if not entry and not learned:
            _learn_public_track(learned_path, track)
    except (OSError, ValueError, IndexError, KeyError):
        pass
    return None


def _spotify_window():
    pids = {p.pid for p in psutil.process_iter(["name"]) if (p.info["name"] or "").lower() == "spotify.exe"}
    windows = []

    def collect(hwnd, _):
        if (win32process.GetWindowThreadProcessId(hwnd)[1] in pids
                and win32gui.GetClassName(hwnd) in ("Chrome_WidgetWin_1", "Chrome_WidgetWin_0")
                and win32gui.GetWindowText(hwnd) and win32gui.IsWindowVisible(hwnd)):
            windows.append(hwnd)
        return True

    win32gui.EnumWindows(collect, None)
    if len(windows) != 1:
        raise PlaylistError("请打开 Spotify 桌面主窗口，并播放要加入歌单的歌曲。")
    return windows[0]


class SpotifyWindow:
    def __init__(self, hwnd):
        self.hwnd = hwnd
        self.u = GetModule("UIAutomationCore.dll")
        self.ui = CreateObject(self.u.CUIAutomation, interface=self.u.IUIAutomation)
        self.root = self.ui.ElementFromHandle(hwnd)

    def find(self, root, kind, names=()):
        u, ui = self.u, self.ui
        cond = ui.CreatePropertyCondition(u.UIA_ControlTypePropertyId, kind)
        if names:
            named = ui.CreatePropertyCondition(u.UIA_NamePropertyId, names[0])
            for name in names[1:]:
                named = ui.CreateOrCondition(named, ui.CreatePropertyCondition(u.UIA_NamePropertyId, name))
            cond = ui.CreateAndCondition(cond, named)
        found = root.FindAll(u.TreeScope_Descendants, cond)
        return [found.GetElement(i) for i in range(found.Length)]

    def one(self, root, kind, names):
        found = self.find(root, kind, names)
        if len(found) > 1:
            raise PlaylistError("Spotify 中有多个同名项目，已停止添加。")
        return found[0] if found else None

    def bar_track(self, bar=None):
        u = self.u
        if bar is None:
            bar = self.one(self.root, u.UIA_GroupControlTypeId, PLAY_BAR)
        links = self.find(bar, u.UIA_HyperlinkControlTypeId) if bar else []
        if len(links) >= 2:
            return links[0].CurrentName, ", ".join(link.CurrentName for link in links[1:])
        return None

    def song_link(self, title, artist):
        u = self.u
        bar = self.one(self.root, u.UIA_GroupControlTypeId, PLAY_BAR)
        if not bar:
            return None
        links = self.find(bar, u.UIA_HyperlinkControlTypeId)
        if not links:
            return None
        if _norm(links[0].CurrentName) != _norm(title):
            raise PlaylistError("Spotify 已切歌，请查看最新曲名后再点加号。")
        artists = [link.CurrentName for link in links[1:]]
        if not artists or _artist_names(artist) not in (_artist_names(", ".join(artists)), _artist_names(artists[0])):
            raise PlaylistError("当前 Spotify 歌手与预览不一致，请刷新曲目后重试。")
        address = str(links[0].GetCurrentPropertyValue(u.UIA_ValueValuePropertyId) or "")
        if any(part in address for part in ("/episode/", "/show/")):
            raise PlaylistError("当前项目是播客，请播放要加入歌单的歌曲。")
        return links[0]

    def invoke(self, element):
        u = self.u
        pattern = element.GetCurrentPattern(u.UIA_InvokePatternId)
        if pattern:
            pattern.QueryInterface(u.IUIAutomationInvokePattern).Invoke()
        else:
            element.GetCurrentPattern(u.UIA_LegacyIAccessiblePatternId).QueryInterface(
                u.IUIAutomationLegacyIAccessiblePattern).DoDefaultAction()

    def sheet(self):
        u = self.u
        return self.root.FindFirst(u.TreeScope_Descendants,
                                   self.ui.CreatePropertyCondition(u.UIA_AutomationIdPropertyId, "curation-sheet-list"))

    def click_in_spotify(self, element):
        """部分 Spotify 按钮仅响应指针。只向自己的渲染窗口派发，鼠标保持原位。"""
        dpi = ctypes.windll.user32.SetThreadDpiAwarenessContext
        dpi.argtypes, dpi.restype = [ctypes.c_void_p], ctypes.c_void_p
        previous = dpi(-4)  # UIA 返回物理像素。
        try:
            r = element.CurrentBoundingRectangle
            point = ((r.left + r.right) // 2, (r.top + r.bottom) // 2)
            renderers = []

            def collect(hwnd, _):
                if win32gui.GetClassName(hwnd) == "Chrome_RenderWidgetHostHWND" and win32gui.IsWindowVisible(hwnd):
                    left, top, right, bottom = win32gui.GetWindowRect(hwnd)
                    if left <= point[0] < right and top <= point[1] < bottom:
                        renderers.append(hwnd)
                return True

            win32gui.EnumChildWindows(self.hwnd, collect, None)
            if len(renderers) != 1 or r.right <= r.left or r.bottom <= r.top:
                raise PlaylistError("Spotify 歌单按钮暂不可见，请打开其桌面窗口。")
            hwnd = renderers[0]
            x, y = win32gui.ScreenToClient(hwnd, point)
            position = (y << 16) | (x & 0xffff)
            win32gui.PostMessage(hwnd, win32con.WM_MOUSEMOVE, 0, position)
            win32gui.PostMessage(hwnd, win32con.WM_LBUTTONDOWN, win32con.MK_LBUTTON, position)
            win32gui.PostMessage(hwnd, win32con.WM_LBUTTONUP, 0, position)
        finally:
            if previous:
                dpi(previous)

    def membership(self, title, artist):
        """Spotify 的绿色勾可能表示收藏在别处，只有目标歌单自己的复选框可以作准。"""
        u = self.u
        if self.sheet():
            raise PlaylistError("请先完成或关闭 Spotify 中已打开的歌单选择。")
        if not self.song_link(title, artist):
            return None
        bar = self.one(self.root, u.UIA_GroupControlTypeId, PLAY_BAR)
        opener = self.one(bar, u.UIA_ButtonControlTypeId, ADD_MENU)
        if not opener:
            return None  # 未收藏时按钮的名称是「添加至已点赞的歌曲」。
        self.click_in_spotify(opener)
        sheet = _wait(self.sheet, 1.8)
        if not sheet:
            return None
        try:
            item = _wait(lambda: self.one(sheet, u.UIA_CheckBoxControlTypeId, (PLAYLIST,)), 1)
            if not item or not self.song_link(title, artist):
                return None
            toggle = item.GetCurrentPattern(u.UIA_TogglePatternId).QueryInterface(u.IUIAutomationTogglePattern)
            return toggle.CurrentToggleState == u.ToggleState_On
        finally:
            form = self.ui.ControlViewWalker.GetParentElement(sheet)
            cancel = self.one(form, u.UIA_ButtonControlTypeId, ("取消", "Cancel"))
            if cancel:
                self.click_in_spotify(cancel)
                _wait(lambda: not self.sheet(), 1)


def _wait(read, seconds=3):
    until = time.monotonic() + seconds
    while time.monotonic() < until:
        result = read()
        if result:
            return result
        time.sleep(.12)
    return None


def current_song():
    """读取 Spotify 播放栏，不唤醒窗口。"""
    comtypes.CoInitialize()
    try:
        return SpotifyWindow(_spotify_window()).bar_track()
    except (PlaylistError, comtypes.COMError, OSError, pywintypes.error):
        return None
    finally:
        comtypes.CoUninitialize()


def upcoming_song():
    """读取客户端已显示的队列预告，窗口保持原状。"""
    comtypes.CoInitialize()
    try:
        window = SpotifyWindow(_spotify_window())
        u = window.u
        heading = window.one(window.root, u.UIA_TextControlTypeId,
                             ("队列中的下一首歌", "佇列中的下一首歌曲", "Next in queue", "Next in Queue"))
        if heading:
            walker = window.ui.ControlViewWalker
            entry = walker.GetNextSiblingElement(heading)
            if entry and entry.CurrentControlType == u.UIA_ButtonControlTypeId:
                entry = walker.GetNextSiblingElement(entry)
            if entry and entry.CurrentControlType == u.UIA_GroupControlTypeId and entry.CurrentName:
                artists = window.find(entry, u.UIA_HyperlinkControlTypeId)
                if artists:
                    return entry.CurrentName, ", ".join(artist.CurrentName for artist in artists)
    except (PlaylistError, comtypes.COMError, OSError, pywintypes.error):
        pass
    finally:
        comtypes.CoUninitialize()


def toggle_playback(target_playing=None):
    """系统媒体会话不可用时，按 Spotify 自己的播放键，用窗口标题核实结果。"""
    comtypes.CoInitialize()
    try:
        hwnd = _spotify_window()
        # 最小化时按钮名称可能停留在旧状态，但窗口标题仍随播放切换。
        def is_playing():
            return " - " in win32gui.GetWindowText(hwnd)

        before = is_playing()
        if before == target_playing:
            return True
        if target_playing is None:
            target_playing = not before
        window = SpotifyWindow(hwnd)
        u = window.u
        bar = window.one(window.root, u.UIA_GroupControlTypeId, PLAY_BAR)
        button = bar and window.one(bar, u.UIA_ButtonControlTypeId, ("播放", "暂停", "暫停", "Play", "Pause"))
        if not button:
            return False
        window.invoke(button)
        return bool(_wait(lambda: win32gui.IsWindow(hwnd) and is_playing() == target_playing, 2))
    except (PlaylistError, comtypes.COMError, OSError, pywintypes.error):
        return False
    finally:
        comtypes.CoUninitialize()


def next_track():
    """只按一次 Spotify 的下一首，返回客户端实际换到的曲目。"""
    comtypes.CoInitialize()
    try:
        hwnd = _spotify_window()
        window = SpotifyWindow(hwnd)
        u = window.u
        bar = window.one(window.root, u.UIA_GroupControlTypeId, PLAY_BAR)
        button = bar and window.one(bar, u.UIA_ButtonControlTypeId, ("下一首", "下一曲", "Next", "Next track"))
        if not button or not button.CurrentIsEnabled:
            return None

        def caption_track():
            artist, sep, title = win32gui.GetWindowText(hwnd).partition(" - ")
            return (title, artist) if sep and title and artist else None

        # 播放时窗口标题比最小化后的 UIA 文本及时。暂停时标题没有曲名。
        before = caption_track()
        was_paused = before is None
        if was_paused:
            before = window.bar_track(bar)
        window.invoke(button)

        def changed():
            track = caption_track()
            if was_paused:
                if track and before and track[0] != before[0]:
                    return track
                track = window.bar_track(bar)
            return track if before and track and track != before else None

        return _wait(changed, 3)
    except (PlaylistError, comtypes.COMError, OSError, pywintypes.error):
        return None
    finally:
        comtypes.CoUninitialize()


def _add(title, artist):
    hwnd = _spotify_window()
    was_minimized = win32gui.IsIconic(hwnd)
    if was_minimized:
        win32gui.ShowWindow(hwnd, win32con.SW_SHOWNOACTIVATE)
    try:
        window = SpotifyWindow(hwnd)
        u = window.u
        link = _wait(lambda: window.song_link(title, artist))
        if not link:
            raise PlaylistError("没有读到 Spotify 播放栏，请确认已打开桌面客户端。")
        if window.membership(title, artist) is True:
            return "exists"
        link = window.song_link(title, artist)
        if not link:
            raise PlaylistError("读取歌单期间 Spotify 播放栏已改变。")
        link.QueryInterface(u.IUIAutomationElement3).ShowContextMenu()
        menu = _wait(lambda: window.one(window.root, u.UIA_MenuControlTypeId, (title,)))
        entry = menu and window.one(menu, u.UIA_MenuItemControlTypeId, ADD_MENU)
        if not entry:
            raise PlaylistError("Spotify 未显示当前歌曲的「加入歌单」菜单。")
        window.invoke(entry)
        submenu = _wait(lambda: window.one(window.root, u.UIA_MenuControlTypeId, ADD_MENU))
        target = submenu and window.one(submenu, u.UIA_MenuItemControlTypeId, (PLAYLIST,))
        if not target:
            raise PlaylistError(f"当前 Spotify 账户的可写歌单中没有找到「{PLAYLIST}」。")
        if not window.song_link(title, artist) or not window.one(window.root, u.UIA_MenuControlTypeId, (title,)):
            raise PlaylistError("Spotify 曲目发生变化，请再次点加号。")
        # 从此处起可能已经写入。读取结果出错时不重发，也不把菜单关闭当作写入成功。
        try:
            window.invoke(target)
            known = _wait(lambda: window.membership(title, artist), 4)
            return "added" if known else "unconfirmed"
        except (PlaylistError, comtypes.COMError):
            return "unconfirmed"
    finally:
        if was_minimized and win32gui.IsWindow(hwnd):
            win32gui.ShowWindow(hwnd, win32con.SW_SHOWMINNOACTIVE)


def add_current(title, artist):
    global _receipt
    # 一个客户端菜单同时只处理一首。网络重试和多个预览页不会连续触发两次相同写入。
    with _lock:
        try:
            source = _source()
        except (OSError, ValueError, IndexError, KeyError):
            source = None
        stamp = (source[0], source[2]) if source else None
        if (_receipt and _receipt[:2] == (title, artist) and _receipt[4] == stamp
                and time.monotonic() - _receipt[3] < 12):
            return _receipt[2]
        comtypes.CoInitialize()
        try:
            state = _add(title, artist)
            _receipt = (title, artist, state, time.monotonic(), stamp)
            return state
        except comtypes.COMError as exc:
            raise PlaylistError("Spotify 的菜单暂时不可用，请回到桌面客户端后重试。") from exc
        finally:
            comtypes.CoUninitialize()
