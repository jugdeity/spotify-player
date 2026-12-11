import json
import os
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, call, patch

from fastapi.testclient import TestClient

from app import quota


def sample():
    return {"status": "SUCCESS", "command": {"name": "usage", "data": {"groups": [
        {"name": "Gemini Models", "buckets": [
            {"window": "weekly", "remaining_fraction": 0.07, "reset_time": "2031-01-01T08:00:00Z"},
            {"window": "5h", "remaining_fraction": 1, "reset_time": "1970-01-01T00:00:00Z"}]},
        {"name": "Claude and GPT models", "buckets": [
            {"window": "5h", "remaining_fraction": 0.34, "reset_time": "2031-01-01T10:00:00+02:00"}]}
    ]}}}


class AntigravityCliTests(unittest.TestCase):
    def test_finds_cli_on_path(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, PATH=folder):
            exe = Path(folder) / "agy.exe"
            exe.touch()
            self.assertEqual(Path(quota.antigravity_cli()), exe)


class AntigravityTests(unittest.TestCase):
    def setUp(self):
        self.cache = {"next": 0, "busy": False, "groups": [], "updated_at": None, "status": "loading"}
        cache_patch = patch.object(quota, "_agy_cache", self.cache)
        cache_patch.start()
        self.addCleanup(cache_patch.stop)
        cli_patch = patch.object(quota, "antigravity_cli", return_value=r"C:\tools\agy.exe")
        self.cli = cli_patch.start()
        self.addCleanup(cli_patch.stop)

    def test_real_output_shape_and_independent_groups(self):
        groups = quota._antigravity_groups(sample())
        short, week = groups[0]["windows"]
        self.assertEqual((short["window_minutes"], short["used"], short["resets_at"]), (300, 0, None))
        self.assertEqual((week["window_minutes"], week["used"]), (10080, 93))
        other = groups[1]["windows"][0]
        self.assertEqual(other["used"], 66)
        self.assertEqual(week["resets_at"], other["resets_at"])
        self.cache.update(groups=groups, updated_at=100, next=float("inf"), status="ok")
        with patch.object(quota.time, "time", return_value=week["resets_at"] - 61):
            view = quota.antigravity()
        self.assertEqual(view["wk"]["left"], "2分后重置")
        self.assertEqual(view["group"], "Gemini Models")
        with patch.object(quota.time, "time", return_value=week["resets_at"]):
            view = quota.antigravity()
        self.assertIsNone(view["wk"])
        self.assertEqual(len(view["groups"]), 1)

    def test_count_only_and_unusable_buckets(self):
        result = sample()
        group = result["command"]["data"]["groups"][0]
        group["buckets"] = [
            {"remaining_fraction": -1}, {"remaining_fraction": True}, {"remaining_fraction": 2},
            {"disabled": True, "remaining_fraction": 1}, {}, None,
            {"window": "weekly", "remaining_amount": 3, "reset_time": "unknown"}]
        rows = quota._antigravity_groups(result)[0]["windows"]
        self.assertEqual(rows, [{"window_minutes": 10080, "remaining_amount": 3, "used": None, "resets_at": None}])

    def test_timeout_failure_and_empty_are_cached(self):
        for response, status in [(subprocess.TimeoutExpired("agy", 45), "timeout"),
                                 (FileNotFoundError(), "unavailable"),
                                 (subprocess.CalledProcessError(1, "agy"), "unavailable"),
                                 (b"invalid json", "unavailable"),
                                 (b'{"status":"ERROR"}', "unavailable"),
                                 (b'{"status":"SUCCESS","command":{"name":"usage","data":{"groups":[]}}}', "empty")]:
            with self.subTest(status=status), patch.object(quota.subprocess, "run") as run:
                if isinstance(response, Exception):
                    run.side_effect = response
                else:
                    run.return_value.stdout = response
                with patch.object(quota.time, "monotonic", return_value=100):
                    quota._refresh_antigravity()
                with patch.object(quota.time, "monotonic", return_value=399):
                    view = quota.antigravity()
                self.assertEqual((view["status"], view["windows"], view["used"]), (status, [], None))
                self.assertEqual(self.cache["next"], 400)
                self.assertEqual(run.call_count, 1)

    def test_cold_refresh_is_nonblocking_and_single_flight(self):
        started, release = threading.Event(), threading.Event()
        workers = []

        def read(args, **kwargs):
            self.assertEqual(args[1:], ["usage", "--json"])
            self.assertEqual(kwargs["timeout"], 45)
            workers.append(threading.current_thread())
            started.set()
            if not release.wait(timeout=2):
                raise TimeoutError()
            return subprocess.CompletedProcess(args, 0, json.dumps(sample()).encode())

        with patch.object(quota.subprocess, "run", side_effect=read) as run:
            self.assertEqual(quota.antigravity()["status"], "loading")
            self.assertTrue(started.wait(timeout=2))
            try:
                self.assertEqual(quota.antigravity()["windows"], [])
            finally:
                release.set()
                workers[0].join(timeout=2)
            self.assertEqual(quota.antigravity()["status"], "ok")
            self.assertEqual(run.call_count, 1)

    def test_quota_cli_uses_a_hidden_console_that_helpers_can_inherit(self):
        with patch.object(quota.subprocess, "run") as run:
            run.return_value.stdout = json.dumps(sample()).encode()
            quota._refresh_antigravity()
        args, options = run.call_args
        self.assertEqual(args[0], [self.cli.return_value, "usage", "--json"])
        self.assertEqual(options["creationflags"], subprocess.CREATE_NEW_CONSOLE)
        startup = options["startupinfo"]
        self.assertTrue(startup.dwFlags & subprocess.STARTF_USESHOWWINDOW)
        self.assertEqual(startup.wShowWindow, subprocess.SW_HIDE)

    def test_failure_keeps_valid_windows_until_reset_or_successful_empty(self):
        groups = quota._antigravity_groups(sample())
        reset = groups[0]["windows"][1]["resets_at"]
        self.cache.update(groups=groups, status="ok", updated_at=123)
        for output, status in [(subprocess.TimeoutExpired("agy", 45), "timeout"),
                               (b'{"status":"SUCCESS","command":{"name":"usage","data":{"groups":{}}}}', "unavailable")]:
            with self.subTest(status=status), patch.object(quota.subprocess, "run") as run:
                if isinstance(output, Exception):
                    run.side_effect = output
                else:
                    run.return_value.stdout = output
                quota._refresh_antigravity()
                with patch.object(quota.time, "time", return_value=reset - 1):
                    view = quota.antigravity()
                self.assertEqual((view["status"], view["updated_at"], view["wk"]["used"]), (status, 123, 93))
                with patch.object(quota.time, "time", return_value=reset):
                    self.assertIsNone(quota.antigravity()["wk"])
        with patch.object(quota.subprocess, "run") as run:
            run.return_value.stdout = b'{"status":"SUCCESS","command":{"name":"usage","data":{"groups":[]}}}'
            quota._refresh_antigravity()
        view = quota.antigravity()
        self.assertEqual((view["status"], view["groups"]), ("empty", []))

    def test_own_quota_queries_are_not_active_sessions(self):
        check = Mock(info={"name": "AGY.EXE"})
        check.ppid.return_value = os.getpid()
        codex_check = Mock(info={"name": "codex.exe"})
        codex_check.ppid.return_value = os.getpid()
        closed = Mock(info={"name": "agy.exe"})
        closed.ppid.side_effect = quota.psutil.NoSuchProcess(42)
        active = Mock(info={"name": "agy.exe"})
        active.ppid.return_value = os.getpid() + 1
        processes = [check, codex_check, closed]
        with patch.object(quota.psutil, "process_iter", return_value=processes), patch.object(quota, "_window_titles") as titles:
            self.assertEqual(quota.running(), set())
            processes.append(active)
            self.assertEqual(quota.running(), {"antigravity"})
            titles.assert_not_called()


class QuotaAPITests(unittest.TestCase):
    def setUp(self):
        with patch("app.db.init"):
            from app import main
        self.main = main
        cache = patch.object(main, "_quota_cache", {})
        cache.start()
        self.addCleanup(cache.stop)
        self.client = TestClient(main.app)  # GET 只读取缓存，无需启动后台服务。
        self.addCleanup(self.client.close)

    def cards(self):
        response = self.client.get("/api/quota")
        self.assertEqual(response.status_code, 200)
        return {card["key"]: card for card in response.json()}

    def test_prefers_live_desktop_and_falls_back_to_cli(self):
        main = self.main
        waiting = self.cards()["antigravity"]
        self.assertEqual((waiting["status"], waiting["groups"]), ("desktop_waiting", []))
        windows = [{"label": "周额度", "used": 23}]
        good = {**waiting, "updated_at": 200, "status": "ok", "windows": windows, "source": "desktop",
                "groups": [{"name": "Gemini", "windows": windows}]}
        closed = {**good, "status": "desktop_closed"}
        loading = {**waiting, "source": "cli", "status": "loading"}
        cli_read = {**good, "source": "cli", "updated_at": 205}
        cli_stale = {**cli_read, "status": "timeout"}
        with patch.object(main.antigravity_desktop, "card", side_effect=[good, closed, closed, closed, OSError(), good]), \
                patch.object(quota, "running") as running, \
                patch.object(quota, "antigravity", side_effect=[loading, cli_read, cli_stale, cli_read]) as cli:
            for expected, cli_calls in ((good, 0), ({**closed, "status": "loading"}, 1),
                                        (cli_read, 2), (cli_stale, 3), (cli_read, 4), (good, 4)):
                main._refresh_quota("antigravity")
                self.assertEqual(self.cards()["antigravity"], expected)
                self.assertEqual(self.cards()["antigravity"], expected)
                self.assertEqual(cli.call_count, cli_calls)
            running.assert_not_called()
        for path in ("/", "/app.js", "/style.css", "/antigravity.svg"):
            self.assertEqual(self.client.get(path).status_code, 200)

    def test_failed_source_leaves_other_cards_available(self):
        main = self.main
        active = {"claude", "codex"}
        cli_card = {**main._AGY_WAITING, "source": "cli", "status": "timeout"}
        with patch.object(quota, "running", return_value=active), \
                patch.object(quota, "claude") as claude, patch.object(quota, "codex") as codex, \
                patch.object(quota, "antigravity", return_value=cli_card), \
                patch.object(main.antigravity_desktop, "card") as desktop:
            for i, failed in enumerate(main._QUOTA_KEYS):
                with self.subTest(failed=failed):
                    for key, source in (("claude", claude), ("codex", codex), ("antigravity", desktop)):
                        source.side_effect = RuntimeError() if key == failed else None
                        source.return_value = {"key": key, "windows": [{"used": i}], "status": "ok"}
                        main._refresh_quota(key)
                    cards = self.cards()
                    self.assertEqual(set(cards), set(main._QUOTA_KEYS))
                    for key in main._QUOTA_KEYS:
                        if key != failed:
                            self.assertEqual(cards[key]["windows"], [{"used": i}])
                    if failed == "antigravity":
                        self.assertEqual(cards[failed], cli_card)
                    else:
                        self.assertEqual(cards[failed]["windows"], [])
            active.clear()
            main._refresh_quota("claude")
            main._refresh_quota("codex")
            self.assertEqual(list(self.cards()), ["antigravity"])

    def test_start_and_poll_do_not_block_codex_during_desktop_read(self):
        main = self.main
        entered, codex_ready, release, agy_ready = (threading.Event() for _ in range(4))

        def slow_desktop():
            entered.set()
            release.wait()
            return {**main._AGY_WAITING, "status": "desktop_closed"}

        refresh = main._refresh_quota

        def refresh_and_signal(key):
            refresh(key)
            if key == "codex":
                codex_ready.set()
            if key == "antigravity":
                agy_ready.set()

        self.addCleanup(release.set)
        with patch.object(quota, "running", return_value={"codex"}), \
                patch.object(quota, "codex", return_value={"key": "codex", "windows": []}), \
                patch.object(main, "_refresh_quota", side_effect=refresh_and_signal), \
                patch.object(main.antigravity_desktop, "card", side_effect=slow_desktop) as desktop, \
                patch.object(quota, "antigravity", return_value=main._AGY_WAITING) as cli, patch.object(main.clash, "start"), \
                patch.object(main.v2ray, "start"), patch.object(main.kiwivm, "start"), patch.object(main.kiwivm, "stop"):
            with TestClient(main.app):
                try:
                    self.assertTrue(entered.wait(2))
                    self.assertTrue(codex_ready.wait(2))
                    for _ in range(3):
                        cards = self.cards()
                        self.assertIn("codex", cards)
                        self.assertEqual(cards["antigravity"]["status"], "desktop_waiting")
                    self.assertEqual(desktop.call_count, 1)
                    cli.assert_not_called()
                finally:
                    release.set()
                    self.assertTrue(agy_ready.wait(2))

    def test_desktop_loop_reads_once_per_five_second_interval(self):
        stop = Mock()
        stop.is_set.side_effect = [False, False, True]
        comtypes = self.main.antigravity_desktop.comtypes
        with patch.object(comtypes, "CoInitializeEx") as initialize, \
                patch.object(comtypes, "CoUninitialize") as uninitialize, \
                patch.object(self.main.antigravity_desktop, "card", return_value={**self.main._AGY_WAITING, "status": "ok"}) as desktop:
            self.main._quota_loop("antigravity", stop)
        self.assertEqual(desktop.call_count, 2)
        self.assertEqual(stop.wait.call_args_list, [call(5), call(5)])
        initialize.assert_called_once_with(comtypes.COINIT_MULTITHREADED)
        uninitialize.assert_called_once_with()
