"""Tests for packages/agy-prevent-sleep/scripts/prevent-sleep.py."""

import importlib.util
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT_PATH = (
    REPO_ROOT
    / "packages"
    / "agy-prevent-sleep"
    / "scripts"
    / "prevent-sleep.py"
)


def _load_module():
    spec = importlib.util.spec_from_file_location("prevent_sleep", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["prevent_sleep"] = module
    spec.loader.exec_module(module)
    return module


ps_mod = _load_module()


class TestSanitizeAndConfig(unittest.TestCase):
    def test_sanitize_id(self) -> None:
        self.assertEqual(ps_mod.sanitize_id("abc-123_XYZ"), "abc-123_XYZ")
        self.assertEqual(ps_mod.sanitize_id("../a/b c"), "___a_b_c")
        self.assertEqual(ps_mod.sanitize_id(""), "default")
        self.assertEqual(len(ps_mod.sanitize_id("a" * 200)), 128)

    def test_load_config_defaults(self) -> None:
        with mock.patch.dict(os.environ, {}, clear=True):
            cfg = ps_mod.load_config()
        self.assertEqual(cfg.caffeinate_bin, "/usr/bin/caffeinate")
        self.assertEqual(cfg.pid_dir, Path("/tmp/agy-prevent-sleep"))
        self.assertEqual(cfg.timeout_seconds, 3600)
        self.assertEqual(cfg.refresh_interval_seconds, 1200)
        self.assertAlmostEqual(cfg.overlap_seconds, 0.3)

    def test_load_config_env_overrides_and_clamping(self) -> None:
        env = {
            "AGY_PREVENT_SLEEP_TIMEOUT_SECONDS": "600",
            # default refresh (1200) >= timeout (600) -> clamped to timeout // 3 = 200
            "AGY_PREVENT_SLEEP_OVERLAP_SECONDS": "5.0",
            "AGY_PREVENT_SLEEP_PID_DIR": "/tmp/custom-pid-dir",
        }
        with mock.patch.dict(os.environ, env, clear=True):
            cfg = ps_mod.load_config()
        self.assertEqual(cfg.timeout_seconds, 600)
        self.assertEqual(cfg.refresh_interval_seconds, 200)
        self.assertAlmostEqual(cfg.overlap_seconds, ps_mod.MAX_OVERLAP_SECONDS)
        self.assertEqual(cfg.pid_dir, Path("/tmp/custom-pid-dir"))

    def test_load_config_invalid_env_fallback(self) -> None:
        env = {
            "AGY_PREVENT_SLEEP_TIMEOUT_SECONDS": "not-an-int",
            "AGY_PREVENT_SLEEP_REFRESH_INTERVAL_SECONDS": "-5",
            "AGY_PREVENT_SLEEP_OVERLAP_SECONDS": "bad",
        }
        with mock.patch.dict(os.environ, env, clear=True):
            cfg = ps_mod.load_config()
        self.assertEqual(cfg.timeout_seconds, 3600)
        self.assertEqual(cfg.refresh_interval_seconds, 1200)
        self.assertAlmostEqual(cfg.overlap_seconds, 0.3)


class TestPidStateAndProcessCheck(unittest.TestCase):
    def test_write_and_read_pid_state_atomic(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pid_file = Path(tmp) / "conv1.pid"
            ps_mod.write_pid_state_atomic(pid_file, 4242, 1700000123.5)
            state = ps_mod.read_pid_state(pid_file)
            self.assertIsNotNone(state)
            assert state is not None
            self.assertEqual(state[0], 4242)
            self.assertAlmostEqual(state[1], 1700000123.5)
            # No leftover temp files
            self.assertEqual(list(Path(tmp).glob("*.tmp")), [])

    def test_read_legacy_plain_pid_format(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pid_file = Path(tmp) / "legacy.pid"
            pid_file.write_text("9876\n", encoding="utf-8")
            state = ps_mod.read_pid_state(pid_file)
            self.assertIsNotNone(state)
            assert state is not None
            self.assertEqual(state[0], 9876)
            self.assertGreater(state[1], 0.0)

    def test_read_corrupt_pid_file_returns_none(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pid_file = Path(tmp) / "corrupt.pid"
            pid_file.write_text("garbage", encoding="utf-8")
            self.assertIsNone(ps_mod.read_pid_state(pid_file))

    def test_is_caffeinate_pid_parses_stat_and_comm(self) -> None:
        with mock.patch.object(
            ps_mod.subprocess,
            "check_output",
            return_value="Ss   /usr/bin/caffeinate\n",
        ):
            self.assertTrue(ps_mod.is_caffeinate_pid(123))

        with mock.patch.object(
            ps_mod.subprocess,
            "check_output",
            return_value="Z+   /usr/bin/caffeinate\n",
        ):
            self.assertFalse(ps_mod.is_caffeinate_pid(123))

        with mock.patch.object(
            ps_mod.subprocess,
            "check_output",
            return_value="S    /bin/sleep\n",
        ):
            self.assertFalse(ps_mod.is_caffeinate_pid(123))

        self.assertFalse(ps_mod.is_caffeinate_pid(0))
        self.assertFalse(ps_mod.is_caffeinate_pid(-1))


class TestLifecycleLogic(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.pid_dir = Path(self._tmpdir.name)
        self.cfg = ps_mod.Config(
            caffeinate_bin="/usr/bin/caffeinate",
            pid_dir=self.pid_dir,
            timeout_seconds=3600,
            refresh_interval_seconds=1200,
            overlap_seconds=0.3,
        )

    def tearDown(self) -> None:
        self._tmpdir.cleanup()

    def test_fresh_start_uses_i_s_t_flags(self) -> None:
        fake_proc = mock.MagicMock()
        fake_proc.pid = 20001
        fake_proc.poll.return_value = None

        with mock.patch.object(ps_mod.os.path, "exists", return_value=True), \
            mock.patch.object(ps_mod.subprocess, "Popen", return_value=fake_proc) as popen_mock, \
            mock.patch.object(ps_mod.time, "sleep") as sleep_mock, \
            mock.patch.object(ps_mod.time, "time", return_value=1000.0):
            ps_mod.start_or_refresh_caffeinate("conv-1", self.cfg)

        popen_mock.assert_called_once()
        cmd = popen_mock.call_args[0][0]
        self.assertEqual(cmd, ["/usr/bin/caffeinate", "-i", "-s", "-t", "3600"])
        sleep_mock.assert_called_once_with(0.3)
        state = ps_mod.read_pid_state(self.pid_dir / "conv-1.pid")
        self.assertEqual(state, (20001, 1000.0))

    def test_keeps_existing_when_below_refresh_interval(self) -> None:
        pid_file = self.pid_dir / "conv-keep.pid"
        ps_mod.write_pid_state_atomic(pid_file, 11111, 1000.0)

        with mock.patch.object(ps_mod.os.path, "exists", return_value=True), \
            mock.patch.object(ps_mod, "is_caffeinate_pid", return_value=True), \
            mock.patch.object(ps_mod.subprocess, "Popen") as popen_mock, \
            mock.patch.object(ps_mod.os, "kill") as kill_mock, \
            mock.patch.object(ps_mod.time, "time", return_value=2199.0):
            ps_mod.start_or_refresh_caffeinate("conv-keep", self.cfg)

        popen_mock.assert_not_called()
        kill_mock.assert_not_called()
        self.assertEqual(ps_mod.read_pid_state(pid_file), (11111, 1000.0))

    def test_spawn_before_kill_order_on_refresh(self) -> None:
        pid_file = self.pid_dir / "conv-rot.pid"
        ps_mod.write_pid_state_atomic(pid_file, 11111, 1000.0)
        events = []

        class FakeProc:
            pid = 22222

            def poll(self):
                events.append("poll")
                return None

        def fake_popen(*args, **kwargs):
            events.append("popen")
            return FakeProc()

        def fake_sleep(sec):
            events.append(("sleep", sec))

        orig_write = ps_mod.write_pid_state_atomic

        def spy_write(path, pid, started_at):
            events.append(("write_pid", pid))
            return orig_write(path, pid, started_at)

        def fake_kill(pid, sig):
            events.append(("kill", pid, sig))

        with mock.patch.object(ps_mod.os.path, "exists", return_value=True), \
            mock.patch.object(ps_mod, "is_caffeinate_pid", return_value=True), \
            mock.patch.object(ps_mod.subprocess, "Popen", side_effect=fake_popen), \
            mock.patch.object(ps_mod.time, "sleep", side_effect=fake_sleep), \
            mock.patch.object(ps_mod, "write_pid_state_atomic", side_effect=spy_write), \
            mock.patch.object(ps_mod.os, "kill", side_effect=fake_kill), \
            mock.patch.object(ps_mod.time, "time", return_value=2200.0):
            ps_mod.start_or_refresh_caffeinate("conv-rot", self.cfg)

        self.assertEqual(
            events,
            [
                "popen",
                ("sleep", 0.3),
                "poll",
                ("write_pid", 22222),
                ("kill", 11111, signal.SIGTERM),
            ],
        )
        self.assertEqual(ps_mod.read_pid_state(pid_file), (22222, 2200.0))

    def test_failed_spawn_preserves_old_process_and_pid_file(self) -> None:
        pid_file = self.pid_dir / "conv-fail.pid"
        ps_mod.write_pid_state_atomic(pid_file, 11111, 1000.0)

        fake_proc = mock.MagicMock()
        fake_proc.pid = 33333
        fake_proc.poll.return_value = 1  # exited immediately

        with mock.patch.object(ps_mod.os.path, "exists", return_value=True), \
            mock.patch.object(ps_mod, "is_caffeinate_pid", return_value=True), \
            mock.patch.object(ps_mod.subprocess, "Popen", return_value=fake_proc), \
            mock.patch.object(ps_mod.time, "sleep"), \
            mock.patch.object(ps_mod.os, "kill") as kill_mock, \
            mock.patch.object(ps_mod.time, "time", return_value=2500.0):
            ps_mod.start_or_refresh_caffeinate("conv-fail", self.cfg)

        kill_mock.assert_not_called()
        self.assertEqual(ps_mod.read_pid_state(pid_file), (11111, 1000.0))

    def test_stop_payload_decisions_and_conversation_isolation(self) -> None:
        with mock.patch.object(ps_mod, "start_or_refresh_caffeinate") as start_mock, \
            mock.patch.object(ps_mod, "stop_caffeinate") as stop_mock:
            res = ps_mod.handle_payload(
                {"hookEventName": "PreInvocation", "conversationId": "c1"},
                self.cfg,
            )
            self.assertEqual(res, {})
            start_mock.assert_called_once_with("c1", self.cfg)
            stop_mock.assert_not_called()

        with mock.patch.object(ps_mod, "start_or_refresh_caffeinate") as start_mock, \
            mock.patch.object(ps_mod, "stop_caffeinate") as stop_mock:
            res = ps_mod.handle_payload(
                {
                    "hookEventName": "Stop",
                    "conversationId": "c1",
                    "fullyIdle": False,
                    "terminationReason": "NO_TOOL_CALL",
                },
                self.cfg,
            )
            self.assertEqual(res, {"decision": "stop"})
            start_mock.assert_called_once_with("c1", self.cfg)
            stop_mock.assert_not_called()

        with mock.patch.object(ps_mod, "start_or_refresh_caffeinate") as start_mock, \
            mock.patch.object(ps_mod, "stop_caffeinate") as stop_mock:
            res = ps_mod.handle_payload(
                {
                    "hookEventName": "Stop",
                    "conversationId": "c1",
                    "fullyIdle": False,
                    "terminationReason": "USER_CANCELED",
                },
                self.cfg,
            )
            self.assertEqual(res, {"decision": "stop"})
            stop_mock.assert_called_once_with("c1", self.cfg)
            start_mock.assert_not_called()

        with mock.patch.object(ps_mod, "start_or_refresh_caffeinate") as start_mock, \
            mock.patch.object(ps_mod, "stop_caffeinate") as stop_mock:
            res = ps_mod.handle_payload(
                {
                    "hookEventName": "Stop",
                    "conversationId": "c2",
                    "fullyIdle": True,
                    "terminationReason": "NO_TOOL_CALL",
                },
                self.cfg,
            )
            self.assertEqual(res, {"decision": "stop"})
            stop_mock.assert_called_once_with("c2", self.cfg)
            start_mock.assert_not_called()


@unittest.skipUnless(
    sys.platform == "darwin" and os.path.exists("/usr/bin/caffeinate"),
    "macOS with /usr/bin/caffeinate is required for live integration tests",
)
class TestMacOSLiveIntegration(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.pid_dir = Path(self._tmpdir.name)
        self.spawned_pids = set()

    def tearDown(self) -> None:
        for pid_file in self.pid_dir.glob("*.pid"):
            state = ps_mod.read_pid_state(pid_file)
            if state is not None:
                self.spawned_pids.add(state[0])
        for pid in self.spawned_pids:
            if ps_mod.is_caffeinate_pid(pid):
                try:
                    os.kill(pid, signal.SIGTERM)
                except OSError:
                    pass
        self._tmpdir.cleanup()

    def _run_hook(self, payload: dict, extra_env: dict) -> dict:
        env = os.environ.copy()
        env["AGY_PREVENT_SLEEP_PID_DIR"] = str(self.pid_dir)
        env.update(extra_env)
        proc = subprocess.run(
            ["/usr/bin/python3", str(SCRIPT_PATH)],
            input=json.dumps(payload),
            capture_output=True,
            text=True,
            check=True,
            env=env,
        )
        return json.loads(proc.stdout.strip())

    def test_end_to_end_keep_rotate_isolate_and_stop(self) -> None:
        base_env = {
            "AGY_PREVENT_SLEEP_TIMEOUT_SECONDS": "60",
            "AGY_PREVENT_SLEEP_REFRESH_INTERVAL_SECONDS": "30",
            "AGY_PREVENT_SLEEP_OVERLAP_SECONDS": "0.2",
        }

        # 1. Start for conv-a
        out = self._run_hook(
            {"hookEventName": "PreInvocation", "conversationId": "conv-a"},
            base_env,
        )
        self.assertEqual(out, {})
        state_a1 = ps_mod.read_pid_state(self.pid_dir / "conv-a.pid")
        self.assertIsNotNone(state_a1)
        assert state_a1 is not None
        pid_a1 = state_a1[0]
        self.spawned_pids.add(pid_a1)
        self.assertTrue(ps_mod.is_caffeinate_pid(pid_a1))

        # Verify command line has -i -s -t 60
        args_out = subprocess.check_output(
            ["/bin/ps", "-p", str(pid_a1), "-o", "args="], text=True
        ).strip()
        self.assertIn("-i -s -t 60", args_out)

        # 2. Second PreInvocation within refresh interval keeps the same PID
        self._run_hook(
            {"hookEventName": "PreInvocation", "conversationId": "conv-a"},
            base_env,
        )
        state_a2 = ps_mod.read_pid_state(self.pid_dir / "conv-a.pid")
        assert state_a2 is not None
        self.assertEqual(state_a2[0], pid_a1)

        # 3. Stop with fullyIdle=False keeps it alive
        out = self._run_hook(
            {
                "hookEventName": "Stop",
                "conversationId": "conv-a",
                "fullyIdle": False,
                "terminationReason": "NO_TOOL_CALL",
            },
            base_env,
        )
        self.assertEqual(out, {"decision": "stop"})
        self.assertTrue(ps_mod.is_caffeinate_pid(pid_a1))

        # 4. Separate conversation conv-b gets its own caffeinate PID
        self._run_hook(
            {"hookEventName": "PreInvocation", "conversationId": "conv-b"},
            base_env,
        )
        state_b = ps_mod.read_pid_state(self.pid_dir / "conv-b.pid")
        assert state_b is not None
        pid_b = state_b[0]
        self.spawned_pids.add(pid_b)
        self.assertNotEqual(pid_a1, pid_b)
        self.assertTrue(ps_mod.is_caffeinate_pid(pid_b))

        # 5. Force refresh (refresh_interval=0) -> spawn-before-kill replaces PID
        rotate_env = dict(base_env)
        rotate_env["AGY_PREVENT_SLEEP_REFRESH_INTERVAL_SECONDS"] = "0"
        self._run_hook(
            {"hookEventName": "PreInvocation", "conversationId": "conv-a"},
            rotate_env,
        )
        state_a3 = ps_mod.read_pid_state(self.pid_dir / "conv-a.pid")
        assert state_a3 is not None
        pid_a3 = state_a3[0]
        self.spawned_pids.add(pid_a3)
        self.assertNotEqual(pid_a3, pid_a1)
        self.assertTrue(ps_mod.is_caffeinate_pid(pid_a3))

        # Wait briefly for old pid_a1 to exit
        for _ in range(20):
            if not ps_mod.is_caffeinate_pid(pid_a1):
                break
            time.sleep(0.05)
        self.assertFalse(ps_mod.is_caffeinate_pid(pid_a1))

        # 6. Stop conv-a (fullyIdle=True) -> terminates pid_a3, leaves conv-b intact
        out = self._run_hook(
            {
                "hookEventName": "Stop",
                "conversationId": "conv-a",
                "fullyIdle": True,
                "terminationReason": "NO_TOOL_CALL",
            },
            base_env,
        )
        self.assertEqual(out, {"decision": "stop"})
        self.assertFalse((self.pid_dir / "conv-a.pid").exists())
        for _ in range(20):
            if not ps_mod.is_caffeinate_pid(pid_a3):
                break
            time.sleep(0.05)
        self.assertFalse(ps_mod.is_caffeinate_pid(pid_a3))
        self.assertTrue(ps_mod.is_caffeinate_pid(pid_b))

        # 7. Stop conv-b via USER_CANCELED even with fullyIdle=False
        out = self._run_hook(
            {
                "hookEventName": "Stop",
                "conversationId": "conv-b",
                "fullyIdle": False,
                "terminationReason": "USER_CANCELED",
            },
            base_env,
        )
        self.assertEqual(out, {"decision": "stop"})
        self.assertFalse((self.pid_dir / "conv-b.pid").exists())
        for _ in range(20):
            if not ps_mod.is_caffeinate_pid(pid_b):
                break
            time.sleep(0.05)
        self.assertFalse(ps_mod.is_caffeinate_pid(pid_b))

    def test_concurrent_invocations_do_not_leak_processes(self) -> None:
        env = os.environ.copy()
        env["AGY_PREVENT_SLEEP_PID_DIR"] = str(self.pid_dir)
        env["AGY_PREVENT_SLEEP_TIMEOUT_SECONDS"] = "60"
        env["AGY_PREVENT_SLEEP_REFRESH_INTERVAL_SECONDS"] = "30"
        env["AGY_PREVENT_SLEEP_OVERLAP_SECONDS"] = "0.2"

        payload = json.dumps(
            {"hookEventName": "PreInvocation", "conversationId": "conv-race"}
        )
        procs = [
            subprocess.Popen(
                ["/usr/bin/python3", str(SCRIPT_PATH)],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                env=env,
            )
            for _ in range(4)
        ]
        for p in procs:
            out, err = p.communicate(payload, timeout=10)
            self.assertEqual(p.returncode, 0, err)
            self.assertEqual(json.loads(out.strip()), {})

        state = ps_mod.read_pid_state(self.pid_dir / "conv-race.pid")
        assert state is not None
        pid = state[0]
        self.spawned_pids.add(pid)
        self.assertTrue(ps_mod.is_caffeinate_pid(pid))

        # Clean up via Stop
        self._run_hook(
            {
                "hookEventName": "Stop",
                "conversationId": "conv-race",
                "fullyIdle": True,
            },
            {},
        )
        for _ in range(20):
            if not ps_mod.is_caffeinate_pid(pid):
                break
            time.sleep(0.05)
        self.assertFalse(ps_mod.is_caffeinate_pid(pid))


if __name__ == "__main__":
    unittest.main()
