import json
import os
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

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
                with patch.object(quota.time, "monotonic", return_value=159):
                    view = quota.antigravity()
                self.assertEqual((view["status"], view["windows"], view["used"]), (status, [], None))
                self.assertEqual(self.cache["next"], 160)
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

    def test_api_and_static_resources_without_startup(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, LOCALAPPDATA=folder), patch("app.db.init"):
            from app import main
        active = {"claude", "codex"}
        old = [{"key": k, "name": k.capitalize(), "windows": [], "h5": None, "wk": None} for k in ("claude", "codex")]
        client = TestClient(main.app)  # 无 lifespan，不启动任何后台服务。
        self.addCleanup(client.close)

        def refresh_cards():
            for key in main._QUOTA_KEYS:
                main._refresh_quota(key, getattr(quota, key))
            response = client.get("/api/quota")
            self.assertEqual(response.status_code, 200)
            return response.json()

        with patch.object(main, "_quota_cache", {}), patch.object(quota, "running", return_value=active), \
                patch.object(quota, "claude", return_value=old[0]), patch.object(quota, "codex", return_value=old[1]), \
                patch.object(quota.time, "time", return_value=200):
            result = subprocess.CompletedProcess([], 0, json.dumps(sample()).encode())
            with patch.object(quota.subprocess, "run", side_effect=[result, subprocess.TimeoutExpired("agy", 45)]):
                for status in ("ok", "timeout"):
                    quota._refresh_antigravity()
                    cards = refresh_cards()
                    self.assertEqual(cards[:2], old)
                    self.assertEqual(len(cards), 3)
                    card = cards[2]
                    self.assertEqual((card["key"], card["status"], card["updated_at"]), ("antigravity", status, 200))
                    self.assertEqual((card["wk"]["used"], len(card["groups"])), (93, 2))

            self.cli.return_value = None
            self.assertEqual(refresh_cards(), old)
            active.add("antigravity")
            self.cache.update(groups=[], updated_at=None, status="unavailable", next=float("inf"))
            card = refresh_cards()[2]
            self.assertEqual((card["key"], card["status"], card["windows"]), ("antigravity", "unavailable", []))
        for path in ("/", "/app.js", "/style.css", "/antigravity.svg"):
            self.assertEqual(client.get(path).status_code, 200)

    def test_one_failed_source_still_publishes_this_round(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, LOCALAPPDATA=folder), patch("app.db.init"):
            from app import main
        active = {"claude", "codex", "antigravity"}
        self.cache.update(groups=quota._antigravity_groups(sample()), next=float("inf"), status="ok", updated_at=100)
        client = TestClient(main.app)
        self.addCleanup(client.close)
        with patch.object(main, "_quota_cache", {}), patch.object(quota, "running", return_value=active), \
                patch.object(quota, "claude") as claude, patch.object(quota, "codex") as codex, \
                patch.object(quota.time, "time", return_value=200):
            for i, failed in enumerate(("antigravity", "claude", "codex"), start=1):
                with self.subTest(failed=failed):
                    for key, source in (("claude", claude), ("codex", codex)):
                        source.side_effect = RuntimeError("刷新失败") if key == failed else None
                        source.return_value = {"key": key, "windows": [{"used": i}]}
                    self.cache.update(next=0 if failed == "antigravity" else float("inf"),
                                      groups=quota._antigravity_groups(sample()), status="ok", updated_at=i)
                    with patch.object(threading.Thread, "start", side_effect=RuntimeError("线程启动失败")):
                        for key in main._QUOTA_KEYS:
                            main._refresh_quota(key, getattr(quota, key))
                    response = client.get("/api/quota")
                    self.assertEqual(response.status_code, 200)
                    cards = {card["key"]: card for card in response.json()}
                    self.assertEqual(set(cards), active)
                    if failed != "antigravity":
                        self.assertEqual(cards[failed]["windows"], [])
                    for key in ("claude", "codex"):
                        if key != failed:
                            self.assertEqual(cards[key]["windows"], [{"used": i}])
                    if failed == "antigravity":
                        self.assertEqual(cards[failed]["status"], "unavailable")
                        self.assertEqual((cards[failed]["wk"]["used"], cards[failed]["updated_at"]), (93, i))
                        self.assertFalse(self.cache["busy"])
                        self.assertGreater(self.cache["next"], quota.time.monotonic())
                    else:
                        self.assertEqual(cards["antigravity"]["updated_at"], i)

    def test_slow_codex_does_not_delay_antigravity(self):
        from app import main

        entered, release = threading.Event(), threading.Event()

        def slow_codex():
            entered.set()
            release.wait(3)
            return {"key": "codex", "windows": []}

        def quick_antigravity():
            return {"key": "antigravity", "groups": [{"name": "Gemini Models"}]}

        with patch.object(main, "_quota_cache", {}), patch.object(quota, "running", return_value={"codex", "antigravity"}), \
                patch.object(quota, "codex", slow_codex), patch.object(quota, "antigravity", quick_antigravity), \
                patch.object(main.clash, "start"), patch.object(main.v2ray, "start"), \
                patch.object(main.kiwivm, "start"), patch.object(main.kiwivm, "stop"):
            with TestClient(main.app) as client:
                try:
                    self.assertTrue(entered.wait(1))
                    end = time.monotonic() + 1
                    while not (cards := client.get("/api/quota").json()) and time.monotonic() < end:
                        time.sleep(.01)
                    self.assertEqual([card["key"] for card in cards], ["antigravity"])
                finally:
                    release.set()
