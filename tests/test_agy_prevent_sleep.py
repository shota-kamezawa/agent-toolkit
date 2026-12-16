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
        self.assertEqual(cfg.pmset_bin, "/usr/bin/pmset")
        self.assertEqual(cfg.pid_dir, Path("/tmp/agy-prevent-sleep"))
        self.assertEqual(cfg.timeout_seconds, 3600)
        self.assertEqual(cfg.refresh_interval_seconds, 1200)
        self.assertAlmostEqual(cfg.overlap_seconds, 0.3)
        self.assertTrue(cfg.prevent_display_sleep)
        self.assertIsNone(cfg.cooldown_seconds)
        self.assertAlmostEqual(cfg.cooldown_poll_seconds, 2.0)

    def test_load_config_env_overrides_and_clamping(self) -> None:
        env = {
            "AGY_PREVENT_SLEEP_TIMEOUT_SECONDS": "600",
            # default refresh (1200) >= timeout (600) -> clamped to timeout // 3 = 200
            "AGY_PREVENT_SLEEP_OVERLAP_SECONDS": "5.0",
            "AGY_PREVENT_SLEEP_PID_DIR": "/tmp/custom-pid-dir",
            "AGY_PREVENT_SLEEP_PREVENT_DISPLAY_SLEEP": "0",
            "AGY_PREVENT_SLEEP_COOLDOWN_SECONDS": "180",
            "AGY_PREVENT_SLEEP_COOLDOWN_POLL_SECONDS": "0.01",
            "AGY_PREVENT_SLEEP_PMSET_BIN": "/custom/pmset",
        }
        with mock.patch.dict(os.environ, env, clear=True):
            cfg = ps_mod.load_config()
        self.assertEqual(cfg.timeout_seconds, 600)
        self.assertEqual(cfg.refresh_interval_seconds, 200)
        self.assertAlmostEqual(cfg.overlap_seconds, ps_mod.MAX_OVERLAP_SECONDS)
        self.assertEqual(cfg.pid_dir, Path("/tmp/custom-pid-dir"))
        self.assertFalse(cfg.prevent_display_sleep)
        self.assertEqual(cfg.cooldown_seconds, 180)
        self.assertAlmostEqual(
            cfg.cooldown_poll_seconds, ps_mod.MIN_COOLDOWN_POLL_SECONDS
        )
        self.assertEqual(cfg.pmset_bin, "/custom/pmset")

    def test_load_config_bool_and_cooldown_variants(self) -> None:
        for false_val in ("0", "false", "FALSE", "no", "off"):
            with mock.patch.dict(
                os.environ,
                {"AGY_PREVENT_SLEEP_PREVENT_DISPLAY_SLEEP": false_val},
                clear=True,
            ):
                self.assertFalse(ps_mod.load_config().prevent_display_sleep)

        for true_val in ("1", "true", "YES", "on"):
            with mock.patch.dict(
                os.environ,
                {"AGY_PREVENT_SLEEP_PREVENT_DISPLAY_SLEEP": true_val},
                clear=True,
            ):
                self.assertTrue(ps_mod.load_config().prevent_display_sleep)

        with mock.patch.dict(
            os.environ,
            {"AGY_PREVENT_SLEEP_COOLDOWN_SECONDS": "0"},
            clear=True,
        ):
            self.assertEqual(ps_mod.load_config().cooldown_seconds, 0)

        with mock.patch.dict(
            os.environ,
            {"AGY_PREVENT_SLEEP_COOLDOWN_SECONDS": "auto"},
            clear=True,
        ):
            self.assertIsNone(ps_mod.load_config().cooldown_seconds)

    def test_load_config_invalid_env_fallback(self) -> None:
        env = {
            "AGY_PREVENT_SLEEP_TIMEOUT_SECONDS": "not-an-int",
            "AGY_PREVENT_SLEEP_REFRESH_INTERVAL_SECONDS": "-5",
            "AGY_PREVENT_SLEEP_OVERLAP_SECONDS": "bad",
            "AGY_PREVENT_SLEEP_PREVENT_DISPLAY_SLEEP": "maybe",
            "AGY_PREVENT_SLEEP_COOLDOWN_SECONDS": "-10",
            "AGY_PREVENT_SLEEP_COOLDOWN_POLL_SECONDS": "nan",
        }
        with mock.patch.dict(os.environ, env, clear=True):
            cfg = ps_mod.load_config()
        self.assertEqual(cfg.timeout_seconds, 3600)
        self.assertEqual(cfg.refresh_interval_seconds, 1200)
        self.assertAlmostEqual(cfg.overlap_seconds, 0.3)
        self.assertTrue(cfg.prevent_display_sleep)
        self.assertIsNone(cfg.cooldown_seconds)
        self.assertAlmostEqual(cfg.cooldown_poll_seconds, 2.0)


class TestPmsetAndInteractionHelpers(unittest.TestCase):
    def test_build_caffeinate_command(self) -> None:
        cfg_with_d = ps_mod.Config(
            caffeinate_bin="/usr/bin/caffeinate",
            pid_dir=Path("/tmp/test"),
            timeout_seconds=3600,
            refresh_interval_seconds=1200,
            overlap_seconds=0.3,
            prevent_display_sleep=True,
        )
        self.assertEqual(
            ps_mod.build_caffeinate_command(cfg_with_d, 1200),
            ["/usr/bin/caffeinate", "-d", "-i", "-s", "-t", "1200"],
        )

        cfg_no_d = cfg_with_d._replace(prevent_display_sleep=False)
        self.assertEqual(
            ps_mod.build_caffeinate_command(cfg_no_d, 1200),
            ["/usr/bin/caffeinate", "-i", "-s", "-t", "1200"],
        )

    def test_parse_pmset_cooldown_seconds(self) -> None:
        sample = """System-wide power settings:
Currently in use:
 standby              1
 disksleep            10
 sleep                1 (sleep prevented by caffeinate, powerd)
 displaysleep         20
 tcpkeepalive         1
"""
        self.assertEqual(ps_mod.parse_pmset_cooldown_seconds(sample), 1200)

        disp_off_sleep_on = """Currently in use:
 displaysleep         0
 sleep                15
"""
        self.assertEqual(
            ps_mod.parse_pmset_cooldown_seconds(disp_off_sleep_on), 900
        )

        both_disabled = """Currently in use:
 displaysleep         0
 sleep                0
"""
        self.assertEqual(ps_mod.parse_pmset_cooldown_seconds(both_disabled), 0)

        huge_value = """Currently in use:
 displaysleep         9999
"""
        self.assertEqual(
            ps_mod.parse_pmset_cooldown_seconds(huge_value),
            ps_mod.MAX_AUTO_COOLDOWN_SECONDS,
        )

        sandbox_minimal = " tcpkeepalive         1\n"
        self.assertIsNone(ps_mod.parse_pmset_cooldown_seconds(sandbox_minimal))

    def test_resolve_cooldown_seconds(self) -> None:
        cfg_auto = ps_mod.Config(
            caffeinate_bin="/usr/bin/caffeinate",
            pid_dir=Path("/tmp/test"),
            timeout_seconds=3600,
            refresh_interval_seconds=1200,
            overlap_seconds=0.3,
            cooldown_seconds=None,
        )
        with mock.patch.object(
            ps_mod, "get_pmset_cooldown_seconds", return_value=1200
        ) as pmset_mock:
            self.assertEqual(ps_mod.resolve_cooldown_seconds(cfg_auto), 1200)
            pmset_mock.assert_called_once_with("/usr/bin/pmset")

        cfg_zero = cfg_auto._replace(cooldown_seconds=0)
        with mock.patch.object(
            ps_mod, "get_pmset_cooldown_seconds", return_value=1200
        ) as pmset_mock:
            self.assertEqual(ps_mod.resolve_cooldown_seconds(cfg_zero), 0)
            pmset_mock.assert_not_called()

        cfg_fixed = cfg_auto._replace(cooldown_seconds=300)
        with mock.patch.object(
            ps_mod, "get_pmset_cooldown_seconds", return_value=1200
        ) as pmset_mock:
            self.assertEqual(ps_mod.resolve_cooldown_seconds(cfg_fixed), 300)
            pmset_mock.assert_not_called()

    def test_is_user_interacted(self) -> None:
        # Invalid / missing idle reading -> False
        self.assertFalse(ps_mod.is_user_interacted(100.0, None, 2.0))
        self.assertFalse(ps_mod.is_user_interacted(100.0, float("nan"), 2.0))
        self.assertFalse(ps_mod.is_user_interacted(100.0, -1.0, 2.0))

        # No user input: idle grows monotonically with elapsed
        self.assertFalse(ps_mod.is_user_interacted(100.0, 102.0, 2.0))
        self.assertFalse(ps_mod.is_user_interacted(0.0, 2.0, 2.0))
        self.assertFalse(ps_mod.is_user_interacted(0.0, 0.0, 0.1))

        # Real input after long idle -> idle drops below initial_idle
        self.assertTrue(ps_mod.is_user_interacted(100.0, 1.5, 2.0))

        # Real input after starting with near-zero idle -> idle < elapsed - margin
        self.assertTrue(ps_mod.is_user_interacted(0.0, 0.3, 2.0))
        self.assertTrue(ps_mod.is_user_interacted(None, 0.2, 1.0))


class TestPidStateAndProcessCheck(unittest.TestCase):
    def test_write_and_read_pid_state_atomic(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pid_file = Path(tmp) / "conv1.pid"
            ps_mod.write_pid_state_atomic(
                pid_file,
                4242,
                1700000123.5,
                phase=ps_mod.PHASE_COOLDOWN,
                watcher_pid=5353,
            )
            state = ps_mod.read_pid_state(pid_file)
            self.assertIsNotNone(state)
            assert state is not None
            self.assertEqual(state.pid, 4242)
            self.assertAlmostEqual(state.started_at, 1700000123.5)
            self.assertEqual(state.phase, ps_mod.PHASE_COOLDOWN)
            self.assertEqual(state.watcher_pid, 5353)
            # No leftover temp files
            self.assertEqual(list(Path(tmp).glob("*.tmp")), [])

    def test_read_legacy_two_field_json_format(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pid_file = Path(tmp) / "legacy_json.pid"
            pid_file.write_text(
                json.dumps({"pid": 4242, "started_at": 1700000123.5}) + "\n",
                encoding="utf-8",
            )
            state = ps_mod.read_pid_state(pid_file)
            self.assertEqual(
                state,
                ps_mod.PidState(
                    pid=4242,
                    started_at=1700000123.5,
                    phase=ps_mod.PHASE_ACTIVE,
                    watcher_pid=None,
                ),
            )

    def test_read_legacy_plain_pid_format(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pid_file = Path(tmp) / "legacy.pid"
            pid_file.write_text("9876\n", encoding="utf-8")
            state = ps_mod.read_pid_state(pid_file)
            self.assertIsNotNone(state)
            assert state is not None
            self.assertEqual(state.pid, 9876)
            self.assertGreater(state.started_at, 0.0)
            self.assertEqual(state.phase, ps_mod.PHASE_ACTIVE)
            self.assertIsNone(state.watcher_pid)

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

    def test_is_watcher_pid_parses_stat_and_args(self) -> None:
        with mock.patch.object(
            ps_mod.subprocess,
            "check_output",
            return_value=(
                "Ss   /usr/bin/python3 /path/to/prevent-sleep.py"
                " --watch-cooldown --conv-id c1\n"
            ),
        ):
            self.assertTrue(ps_mod.is_watcher_pid(456))

        with mock.patch.object(
            ps_mod.subprocess,
            "check_output",
            return_value=(
                "Z    /usr/bin/python3 /path/to/prevent-sleep.py"
                " --watch-cooldown\n"
            ),
        ):
            self.assertFalse(ps_mod.is_watcher_pid(456))

        with mock.patch.object(
            ps_mod.subprocess,
            "check_output",
            return_value="S    /usr/bin/python3 /tmp/other.py\n",
        ):
            self.assertFalse(ps_mod.is_watcher_pid(456))

        self.assertFalse(ps_mod.is_watcher_pid(0))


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
            prevent_display_sleep=True,
            cooldown_seconds=1200,
            cooldown_poll_seconds=2.0,
        )

    def tearDown(self) -> None:
        self._tmpdir.cleanup()

    def test_fresh_start_uses_d_i_s_t_flags_by_default(self) -> None:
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
        self.assertEqual(
            cmd, ["/usr/bin/caffeinate", "-d", "-i", "-s", "-t", "3600"]
        )
        sleep_mock.assert_called_once_with(0.3)
        state = ps_mod.read_pid_state(self.pid_dir / "conv-1.pid")
        self.assertEqual(
            state,
            ps_mod.PidState(
                pid=20001,
                started_at=1000.0,
                phase=ps_mod.PHASE_ACTIVE,
                watcher_pid=None,
            ),
        )

    def test_fresh_start_omits_d_when_display_sleep_allowed(self) -> None:
        cfg_no_d = self.cfg._replace(prevent_display_sleep=False)
        fake_proc = mock.MagicMock()
        fake_proc.pid = 20002
        fake_proc.poll.return_value = None

        with mock.patch.object(ps_mod.os.path, "exists", return_value=True), \
            mock.patch.object(ps_mod.subprocess, "Popen", return_value=fake_proc) as popen_mock, \
            mock.patch.object(ps_mod.time, "sleep"), \
            mock.patch.object(ps_mod.time, "time", return_value=1000.0):
            ps_mod.start_or_refresh_caffeinate("conv-no-d", cfg_no_d)

        cmd = popen_mock.call_args[0][0]
        self.assertEqual(cmd, ["/usr/bin/caffeinate", "-i", "-s", "-t", "3600"])

    def test_keeps_existing_active_when_below_refresh_interval(self) -> None:
        pid_file = self.pid_dir / "conv-keep.pid"
        ps_mod.write_pid_state_atomic(
            pid_file, 11111, 1000.0, phase=ps_mod.PHASE_ACTIVE, watcher_pid=None
        )

        with mock.patch.object(ps_mod.os.path, "exists", return_value=True), \
            mock.patch.object(ps_mod, "is_caffeinate_pid", return_value=True), \
            mock.patch.object(ps_mod.subprocess, "Popen") as popen_mock, \
            mock.patch.object(ps_mod.os, "kill") as kill_mock, \
            mock.patch.object(ps_mod.time, "time", return_value=2199.0):
            ps_mod.start_or_refresh_caffeinate("conv-keep", self.cfg)

        popen_mock.assert_not_called()
        kill_mock.assert_not_called()
        self.assertEqual(
            ps_mod.read_pid_state(pid_file),
            ps_mod.PidState(11111, 1000.0, ps_mod.PHASE_ACTIVE, None),
        )

    def test_preinvocation_promotes_cooldown_to_active_immediately(self) -> None:
        pid_file = self.pid_dir / "conv-promote.pid"
        ps_mod.write_pid_state_atomic(
            pid_file,
            11111,
            1000.0,
            phase=ps_mod.PHASE_COOLDOWN,
            watcher_pid=44444,
        )

        fake_proc = mock.MagicMock()
        fake_proc.pid = 22222
        fake_proc.poll.return_value = None

        with mock.patch.object(ps_mod.os.path, "exists", return_value=True), \
            mock.patch.object(ps_mod, "is_caffeinate_pid", return_value=True), \
            mock.patch.object(ps_mod, "is_watcher_pid", return_value=True), \
            mock.patch.object(ps_mod.subprocess, "Popen", return_value=fake_proc) as popen_mock, \
            mock.patch.object(ps_mod.time, "sleep"), \
            mock.patch.object(ps_mod.os, "kill") as kill_mock, \
            mock.patch.object(ps_mod.time, "time", return_value=1010.0):
            ps_mod.start_or_refresh_caffeinate("conv-promote", self.cfg)

        popen_mock.assert_called_once()
        self.assertEqual(
            ps_mod.read_pid_state(pid_file),
            ps_mod.PidState(22222, 1010.0, ps_mod.PHASE_ACTIVE, None),
        )
        kill_mock.assert_any_call(44444, signal.SIGTERM)
        kill_mock.assert_any_call(11111, signal.SIGTERM)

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

        def spy_write(path, pid, started_at, phase=ps_mod.PHASE_ACTIVE, watcher_pid=None):
            events.append(("write_pid", pid, phase, watcher_pid))
            return orig_write(path, pid, started_at, phase=phase, watcher_pid=watcher_pid)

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
                ("write_pid", 22222, ps_mod.PHASE_ACTIVE, None),
                ("kill", 11111, signal.SIGTERM),
            ],
        )
        self.assertEqual(
            ps_mod.read_pid_state(pid_file),
            ps_mod.PidState(22222, 2200.0, ps_mod.PHASE_ACTIVE, None),
        )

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
        self.assertEqual(
            ps_mod.read_pid_state(pid_file),
            ps_mod.PidState(11111, 1000.0, ps_mod.PHASE_ACTIVE, None),
        )

    def test_stop_transitions_to_cooldown_with_spawn_before_kill_and_watcher(
        self,
    ) -> None:
        pid_file = self.pid_dir / "conv-cool.pid"
        ps_mod.write_pid_state_atomic(
            pid_file, 11111, 1000.0, phase=ps_mod.PHASE_ACTIVE, watcher_pid=None
        )
        events = []

        class FakeProc:
            pid = 22222

            def poll(self):
                events.append("poll")
                return None

        def fake_popen(cmd, *args, **kwargs):
            events.append(("popen", cmd))
            return FakeProc()

        def fake_sleep(sec):
            events.append(("sleep", sec))

        orig_write = ps_mod.write_pid_state_atomic

        def spy_write(path, pid, started_at, phase=ps_mod.PHASE_ACTIVE, watcher_pid=None):
            events.append(("write_pid", pid, phase, watcher_pid))
            return orig_write(path, pid, started_at, phase=phase, watcher_pid=watcher_pid)

        def fake_spawn_watcher(conv_id, target_pid, cooldown_seconds, config):
            events.append(("spawn_watcher", conv_id, target_pid, cooldown_seconds))
            return 55555

        def fake_kill(pid, sig):
            events.append(("kill", pid, sig))

        with mock.patch.object(ps_mod.os.path, "exists", return_value=True), \
            mock.patch.object(ps_mod, "is_caffeinate_pid", return_value=True), \
            mock.patch.object(ps_mod, "is_screen_locked_or_asleep", return_value=False), \
            mock.patch.object(ps_mod.subprocess, "Popen", side_effect=fake_popen), \
            mock.patch.object(ps_mod.time, "sleep", side_effect=fake_sleep), \
            mock.patch.object(ps_mod, "write_pid_state_atomic", side_effect=spy_write), \
            mock.patch.object(ps_mod, "_spawn_cooldown_watcher", side_effect=fake_spawn_watcher), \
            mock.patch.object(ps_mod.os, "kill", side_effect=fake_kill), \
            mock.patch.object(ps_mod.time, "time", return_value=2000.0):
            ps_mod.stop_or_cooldown_caffeinate("conv-cool", self.cfg)

        self.assertEqual(
            events,
            [
                ("popen", ["/usr/bin/caffeinate", "-d", "-i", "-s", "-t", "1200"]),
                ("sleep", 0.3),
                "poll",
                ("write_pid", 22222, ps_mod.PHASE_COOLDOWN, None),
                ("spawn_watcher", "conv-cool", 22222, 1200),
                ("write_pid", 22222, ps_mod.PHASE_COOLDOWN, 55555),
                ("kill", 11111, signal.SIGTERM),
            ],
        )
        self.assertEqual(
            ps_mod.read_pid_state(pid_file),
            ps_mod.PidState(22222, 2000.0, ps_mod.PHASE_COOLDOWN, 55555),
        )

    def test_stop_skips_cooldown_when_already_locked_or_asleep(self) -> None:
        pid_file = self.pid_dir / "conv-locked.pid"
        ps_mod.write_pid_state_atomic(pid_file, 11111, 1000.0)

        with mock.patch.object(ps_mod.os.path, "exists", return_value=True), \
            mock.patch.object(ps_mod, "is_caffeinate_pid", return_value=True), \
            mock.patch.object(ps_mod, "is_screen_locked_or_asleep", return_value=True), \
            mock.patch.object(ps_mod.subprocess, "Popen") as popen_mock, \
            mock.patch.object(ps_mod, "_spawn_cooldown_watcher") as watcher_mock, \
            mock.patch.object(ps_mod.os, "kill") as kill_mock:
            ps_mod.stop_or_cooldown_caffeinate("conv-locked", self.cfg)

        popen_mock.assert_not_called()
        watcher_mock.assert_not_called()
        kill_mock.assert_called_once_with(11111, signal.SIGTERM)
        self.assertFalse(pid_file.exists())

    def test_stop_recovers_manual_lock_during_overlap_transition(self) -> None:
        pid_file = self.pid_dir / "conv-gap-lock.pid"
        ps_mod.write_pid_state_atomic(pid_file, 11111, 1000.0)

        fake_proc = mock.MagicMock()
        fake_proc.pid = 22222
        fake_proc.poll.return_value = None

        # False before lock, False inside lock pre-spawn, True right after overlap sleep
        with mock.patch.object(ps_mod.os.path, "exists", return_value=True), \
            mock.patch.object(ps_mod, "is_caffeinate_pid", return_value=True), \
            mock.patch.object(
                ps_mod,
                "is_screen_locked_or_asleep",
                side_effect=[False, False, True],
            ), \
            mock.patch.object(ps_mod.subprocess, "Popen", return_value=fake_proc), \
            mock.patch.object(ps_mod.time, "sleep"), \
            mock.patch.object(ps_mod, "_spawn_cooldown_watcher") as watcher_mock, \
            mock.patch.object(ps_mod.os, "kill") as kill_mock:
            ps_mod.stop_or_cooldown_caffeinate("conv-gap-lock", self.cfg)

        watcher_mock.assert_not_called()
        kill_mock.assert_any_call(22222, signal.SIGTERM)
        kill_mock.assert_any_call(11111, signal.SIGTERM)
        self.assertFalse(pid_file.exists())

    def test_stop_without_existing_active_does_not_spawn_cooldown(self) -> None:
        with mock.patch.object(ps_mod.os.path, "exists", return_value=True), \
            mock.patch.object(ps_mod, "is_screen_locked_or_asleep", return_value=False), \
            mock.patch.object(ps_mod.subprocess, "Popen") as popen_mock, \
            mock.patch.object(ps_mod, "_spawn_cooldown_watcher") as watcher_mock:
            ps_mod.stop_or_cooldown_caffeinate("conv-missing", self.cfg)

        popen_mock.assert_not_called()
        watcher_mock.assert_not_called()

    def test_stop_does_not_duplicate_running_cooldown(self) -> None:
        pid_file = self.pid_dir / "conv-dup.pid"
        ps_mod.write_pid_state_atomic(
            pid_file,
            22222,
            2000.0,
            phase=ps_mod.PHASE_COOLDOWN,
            watcher_pid=55555,
        )

        with mock.patch.object(ps_mod.os.path, "exists", return_value=True), \
            mock.patch.object(ps_mod, "is_caffeinate_pid", return_value=True), \
            mock.patch.object(ps_mod, "is_watcher_pid", return_value=True), \
            mock.patch.object(ps_mod, "is_screen_locked_or_asleep", return_value=False), \
            mock.patch.object(ps_mod.subprocess, "Popen") as popen_mock, \
            mock.patch.object(ps_mod, "_spawn_cooldown_watcher") as watcher_mock:
            ps_mod.stop_or_cooldown_caffeinate("conv-dup", self.cfg)

        popen_mock.assert_not_called()
        watcher_mock.assert_not_called()

    def test_stop_payload_decisions_and_conversation_isolation(self) -> None:
        with mock.patch.object(ps_mod, "start_or_refresh_caffeinate") as start_mock, \
            mock.patch.object(ps_mod, "stop_caffeinate") as stop_mock, \
            mock.patch.object(ps_mod, "stop_or_cooldown_caffeinate") as cool_mock:
            res = ps_mod.handle_payload(
                {"hookEventName": "PreInvocation", "conversationId": "c1"},
                self.cfg,
            )
            self.assertEqual(res, {})
            start_mock.assert_called_once_with("c1", self.cfg)
            stop_mock.assert_not_called()
            cool_mock.assert_not_called()

        with mock.patch.object(ps_mod, "start_or_refresh_caffeinate") as start_mock, \
            mock.patch.object(ps_mod, "stop_caffeinate") as stop_mock, \
            mock.patch.object(ps_mod, "stop_or_cooldown_caffeinate") as cool_mock:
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
            cool_mock.assert_not_called()

        with mock.patch.object(ps_mod, "start_or_refresh_caffeinate") as start_mock, \
            mock.patch.object(ps_mod, "stop_caffeinate") as stop_mock, \
            mock.patch.object(ps_mod, "stop_or_cooldown_caffeinate") as cool_mock:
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
            cool_mock.assert_not_called()

        with mock.patch.object(ps_mod, "start_or_refresh_caffeinate") as start_mock, \
            mock.patch.object(ps_mod, "stop_caffeinate") as stop_mock, \
            mock.patch.object(ps_mod, "stop_or_cooldown_caffeinate") as cool_mock:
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
            cool_mock.assert_called_once_with("c2", self.cfg)
            stop_mock.assert_not_called()
            start_mock.assert_not_called()


class TestCooldownWatcher(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.pid_dir = Path(self._tmpdir.name)

    def tearDown(self) -> None:
        self._tmpdir.cleanup()

    def test_watcher_releases_immediately_on_screen_lock(self) -> None:
        pid_file = self.pid_dir / "conv-w1.pid"
        ps_mod.write_pid_state_atomic(
            pid_file, 30001, 1000.0, phase=ps_mod.PHASE_COOLDOWN, watcher_pid=99999
        )

        with mock.patch.object(ps_mod, "is_caffeinate_pid", return_value=True), \
            mock.patch.object(ps_mod, "get_hid_idle_seconds", return_value=500.0), \
            mock.patch.object(ps_mod, "is_screen_locked_or_asleep", return_value=True), \
            mock.patch.object(ps_mod.os, "kill") as kill_mock:
            ps_mod.watch_cooldown("conv-w1", 30001, 1200, self.pid_dir, 0.1)

        kill_mock.assert_called_once_with(30001, signal.SIGTERM)
        self.assertFalse(pid_file.exists())

    def test_watcher_releases_on_real_user_interaction(self) -> None:
        pid_file = self.pid_dir / "conv-w2.pid"
        ps_mod.write_pid_state_atomic(
            pid_file, 30002, 1000.0, phase=ps_mod.PHASE_COOLDOWN, watcher_pid=99999
        )

        # initial_idle=300.0 -> poll 1: 300.1 (no interaction) -> poll 2: 0.1 (user moved mouse)
        with mock.patch.object(ps_mod, "is_caffeinate_pid", return_value=True), \
            mock.patch.object(
                ps_mod, "get_hid_idle_seconds", side_effect=[300.0, 300.1, 0.1]
            ), \
            mock.patch.object(ps_mod, "is_screen_locked_or_asleep", return_value=False), \
            mock.patch.object(ps_mod.os, "kill") as kill_mock:
            ps_mod.watch_cooldown("conv-w2", 30002, 1200, self.pid_dir, 0.1)

        kill_mock.assert_called_once_with(30002, signal.SIGTERM)
        self.assertFalse(pid_file.exists())

    def test_watcher_does_not_kill_promoted_active_pid(self) -> None:
        pid_file = self.pid_dir / "conv-race.pid"
        # Simulate that PreInvocation already promoted the file to a new active PID
        ps_mod.write_pid_state_atomic(
            pid_file, 40001, 2000.0, phase=ps_mod.PHASE_ACTIVE, watcher_pid=None
        )

        with mock.patch.object(ps_mod, "is_caffeinate_pid", return_value=True), \
            mock.patch.object(ps_mod, "get_hid_idle_seconds", return_value=0.1), \
            mock.patch.object(ps_mod, "is_screen_locked_or_asleep", return_value=True), \
            mock.patch.object(ps_mod.os, "kill") as kill_mock:
            ps_mod.watch_cooldown("conv-race", 30003, 1200, self.pid_dir, 0.1)

        kill_mock.assert_not_called()
        self.assertEqual(
            ps_mod.read_pid_state(pid_file),
            ps_mod.PidState(40001, 2000.0, ps_mod.PHASE_ACTIVE, None),
        )

    def test_release_cooldown_if_current_checks_phase_and_pid_under_lock(
        self,
    ) -> None:
        pid_file = self.pid_dir / "conv-check.pid"
        ps_mod.write_pid_state_atomic(
            pid_file, 40002, 2000.0, phase=ps_mod.PHASE_ACTIVE, watcher_pid=None
        )
        with mock.patch.object(ps_mod, "is_caffeinate_pid", return_value=True), \
            mock.patch.object(ps_mod.os, "kill") as kill_mock:
            released = ps_mod._release_cooldown_if_current(
                self.pid_dir, "conv-check", 40002
            )
        self.assertFalse(released)
        kill_mock.assert_not_called()
        self.assertTrue(pid_file.exists())

    def test_watcher_cleans_up_pid_file_when_target_exits_naturally(self) -> None:
        pid_file = self.pid_dir / "conv-expired.pid"
        ps_mod.write_pid_state_atomic(
            pid_file, 30004, 1000.0, phase=ps_mod.PHASE_COOLDOWN, watcher_pid=99999
        )

        with mock.patch.object(ps_mod, "is_caffeinate_pid", return_value=False), \
            mock.patch.object(ps_mod, "get_hid_idle_seconds", return_value=500.0), \
            mock.patch.object(ps_mod.os, "kill") as kill_mock:
            ps_mod.watch_cooldown("conv-expired", 30004, 1200, self.pid_dir, 0.1)

        kill_mock.assert_not_called()
        self.assertFalse(pid_file.exists())

    def test_watcher_exits_on_sigterm_without_killing_target(self) -> None:
        pid_file = self.pid_dir / "conv-sigterm.pid"
        ps_mod.write_pid_state_atomic(
            pid_file, 30005, 1000.0, phase=ps_mod.PHASE_COOLDOWN, watcher_pid=99999
        )
        registered_handlers = {}

        def fake_signal(sig, handler):
            registered_handlers[sig] = handler

        def fake_wait(self_event, timeout=None):
            # Trigger SIGTERM during the first wait
            registered_handlers[signal.SIGTERM](signal.SIGTERM, None)
            return True

        with mock.patch.object(ps_mod.signal, "signal", side_effect=fake_signal), \
            mock.patch.object(ps_mod, "is_caffeinate_pid", return_value=True), \
            mock.patch.object(ps_mod, "get_hid_idle_seconds", return_value=500.0), \
            mock.patch.object(ps_mod, "is_screen_locked_or_asleep", return_value=False), \
            mock.patch.object(ps_mod.threading.Event, "wait", autospec=True, side_effect=fake_wait), \
            mock.patch.object(ps_mod.os, "kill") as kill_mock:
            ps_mod.watch_cooldown("conv-sigterm", 30005, 1200, self.pid_dir, 2.0)

        kill_mock.assert_not_called()
        self.assertTrue(pid_file.exists())


@unittest.skipUnless(
    sys.platform == "darwin" and os.path.exists("/usr/bin/caffeinate"),
    "macOS with /usr/bin/caffeinate is required for live integration tests",
)
class TestMacOSLiveIntegration(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.pid_dir = Path(self._tmpdir.name)
        self.spawned_pids = set()
        self.spawned_watchers = set()

    def tearDown(self) -> None:
        for pid_file in self.pid_dir.glob("*.pid"):
            state = ps_mod.read_pid_state(pid_file)
            if state is not None:
                self.spawned_pids.add(state.pid)
                if state.watcher_pid is not None:
                    self.spawned_watchers.add(state.watcher_pid)
        for wpid in self.spawned_watchers:
            if ps_mod.is_watcher_pid(wpid):
                try:
                    os.kill(wpid, signal.SIGTERM)
                except OSError:
                    pass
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
            [sys.executable, str(SCRIPT_PATH)],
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
            "AGY_PREVENT_SLEEP_COOLDOWN_SECONDS": "0",
        }

        # 1. Start for conv-a (default includes -d)
        out = self._run_hook(
            {"hookEventName": "PreInvocation", "conversationId": "conv-a"},
            base_env,
        )
        self.assertEqual(out, {})
        state_a1 = ps_mod.read_pid_state(self.pid_dir / "conv-a.pid")
        self.assertIsNotNone(state_a1)
        assert state_a1 is not None
        pid_a1 = state_a1.pid
        self.spawned_pids.add(pid_a1)
        self.assertTrue(ps_mod.is_caffeinate_pid(pid_a1))
        self.assertEqual(state_a1.phase, ps_mod.PHASE_ACTIVE)

        # Verify command line has -d -i -s -t 60
        args_out = subprocess.check_output(
            ["/bin/ps", "-p", str(pid_a1), "-o", "args="], text=True
        ).strip()
        self.assertIn("-d -i -s -t 60", args_out)

        # 2. Second PreInvocation within refresh interval keeps the same PID
        self._run_hook(
            {"hookEventName": "PreInvocation", "conversationId": "conv-a"},
            base_env,
        )
        state_a2 = ps_mod.read_pid_state(self.pid_dir / "conv-a.pid")
        assert state_a2 is not None
        self.assertEqual(state_a2.pid, pid_a1)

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

        # 4. Separate conversation conv-b with PREVENT_DISPLAY_SLEEP=0 omits -d
        no_d_env = dict(base_env)
        no_d_env["AGY_PREVENT_SLEEP_PREVENT_DISPLAY_SLEEP"] = "0"
        self._run_hook(
            {"hookEventName": "PreInvocation", "conversationId": "conv-b"},
            no_d_env,
        )
        state_b = ps_mod.read_pid_state(self.pid_dir / "conv-b.pid")
        assert state_b is not None
        pid_b = state_b.pid
        self.spawned_pids.add(pid_b)
        self.assertNotEqual(pid_a1, pid_b)
        self.assertTrue(ps_mod.is_caffeinate_pid(pid_b))
        args_b = subprocess.check_output(
            ["/bin/ps", "-p", str(pid_b), "-o", "args="], text=True
        ).strip()
        self.assertIn("-i -s -t 60", args_b)
        self.assertNotIn("-d", args_b)

        # 5. Force refresh (refresh_interval=0) -> spawn-before-kill replaces PID
        rotate_env = dict(base_env)
        rotate_env["AGY_PREVENT_SLEEP_REFRESH_INTERVAL_SECONDS"] = "0"
        self._run_hook(
            {"hookEventName": "PreInvocation", "conversationId": "conv-a"},
            rotate_env,
        )
        state_a3 = ps_mod.read_pid_state(self.pid_dir / "conv-a.pid")
        assert state_a3 is not None
        pid_a3 = state_a3.pid
        self.spawned_pids.add(pid_a3)
        self.assertNotEqual(pid_a3, pid_a1)
        self.assertTrue(ps_mod.is_caffeinate_pid(pid_a3))

        for _ in range(20):
            if not ps_mod.is_caffeinate_pid(pid_a1):
                break
            time.sleep(0.05)
        self.assertFalse(ps_mod.is_caffeinate_pid(pid_a1))

        # 6. Stop conv-a (fullyIdle=True, cooldown=0) -> terminates pid_a3, leaves conv-b intact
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

    def test_cooldown_lifecycle_and_promotion_live(self) -> None:
        if ps_mod.is_screen_locked_or_asleep():
            self.skipTest("Display is asleep or screen is locked in this environment")

        cool_env = {
            "AGY_PREVENT_SLEEP_TIMEOUT_SECONDS": "60",
            "AGY_PREVENT_SLEEP_REFRESH_INTERVAL_SECONDS": "30",
            "AGY_PREVENT_SLEEP_OVERLAP_SECONDS": "0.2",
            "AGY_PREVENT_SLEEP_COOLDOWN_SECONDS": "45",
            "AGY_PREVENT_SLEEP_COOLDOWN_POLL_SECONDS": "10.0",
        }

        # 1. Start active turn
        self._run_hook(
            {"hookEventName": "PreInvocation", "conversationId": "conv-cd"},
            cool_env,
        )
        state_active = ps_mod.read_pid_state(self.pid_dir / "conv-cd.pid")
        assert state_active is not None
        active_pid = state_active.pid
        self.spawned_pids.add(active_pid)
        self.assertEqual(state_active.phase, ps_mod.PHASE_ACTIVE)

        # 2. Stop (fullyIdle=True) -> transitions to cooldown + watcher
        out = self._run_hook(
            {
                "hookEventName": "Stop",
                "conversationId": "conv-cd",
                "fullyIdle": True,
                "terminationReason": "NO_TOOL_CALL",
            },
            cool_env,
        )
        self.assertEqual(out, {"decision": "stop"})
        state_cd = ps_mod.read_pid_state(self.pid_dir / "conv-cd.pid")
        assert state_cd is not None
        cd_pid = state_cd.pid
        watcher_pid = state_cd.watcher_pid
        self.spawned_pids.add(cd_pid)
        if watcher_pid is not None:
            self.spawned_watchers.add(watcher_pid)

        self.assertEqual(state_cd.phase, ps_mod.PHASE_COOLDOWN)
        self.assertNotEqual(cd_pid, active_pid)
        self.assertIsNotNone(watcher_pid)
        self.assertTrue(ps_mod.is_caffeinate_pid(cd_pid))
        assert watcher_pid is not None
        self.assertTrue(ps_mod.is_watcher_pid(watcher_pid))

        args_cd = subprocess.check_output(
            ["/bin/ps", "-p", str(cd_pid), "-o", "args="], text=True
        ).strip()
        self.assertIn("-d -i -s -t 45", args_cd)

        for _ in range(20):
            if not ps_mod.is_caffeinate_pid(active_pid):
                break
            time.sleep(0.05)
        self.assertFalse(ps_mod.is_caffeinate_pid(active_pid))

        # 3. New PreInvocation during cooldown promotes to active and terminates watcher + old cooldown pid
        self._run_hook(
            {"hookEventName": "PreInvocation", "conversationId": "conv-cd"},
            cool_env,
        )
        state_promoted = ps_mod.read_pid_state(self.pid_dir / "conv-cd.pid")
        assert state_promoted is not None
        promoted_pid = state_promoted.pid
        self.spawned_pids.add(promoted_pid)
        self.assertEqual(state_promoted.phase, ps_mod.PHASE_ACTIVE)
        self.assertIsNone(state_promoted.watcher_pid)
        self.assertNotEqual(promoted_pid, cd_pid)
        self.assertTrue(ps_mod.is_caffeinate_pid(promoted_pid))

        for _ in range(30):
            if not ps_mod.is_caffeinate_pid(cd_pid) and not ps_mod.is_watcher_pid(
                watcher_pid
            ):
                break
            time.sleep(0.05)
        self.assertFalse(ps_mod.is_caffeinate_pid(cd_pid))
        self.assertFalse(ps_mod.is_watcher_pid(watcher_pid))

        # 4. USER_CANCELED terminates immediately without cooldown
        self._run_hook(
            {
                "hookEventName": "Stop",
                "conversationId": "conv-cd",
                "fullyIdle": True,
                "terminationReason": "USER_CANCELED",
            },
            cool_env,
        )
        self.assertFalse((self.pid_dir / "conv-cd.pid").exists())
        for _ in range(20):
            if not ps_mod.is_caffeinate_pid(promoted_pid):
                break
            time.sleep(0.05)
        self.assertFalse(ps_mod.is_caffeinate_pid(promoted_pid))

    def test_concurrent_invocations_do_not_leak_processes(self) -> None:
        env = os.environ.copy()
        env["AGY_PREVENT_SLEEP_PID_DIR"] = str(self.pid_dir)
        env["AGY_PREVENT_SLEEP_TIMEOUT_SECONDS"] = "60"
        env["AGY_PREVENT_SLEEP_REFRESH_INTERVAL_SECONDS"] = "30"
        env["AGY_PREVENT_SLEEP_OVERLAP_SECONDS"] = "0.2"
        env["AGY_PREVENT_SLEEP_COOLDOWN_SECONDS"] = "0"

        payload = json.dumps(
            {"hookEventName": "PreInvocation", "conversationId": "conv-race"}
        )
        procs = [
            subprocess.Popen(
                [sys.executable, str(SCRIPT_PATH)],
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
        pid = state.pid
        self.spawned_pids.add(pid)
        self.assertTrue(ps_mod.is_caffeinate_pid(pid))

        # Clean up via Stop
        self._run_hook(
            {
                "hookEventName": "Stop",
                "conversationId": "conv-race",
                "fullyIdle": True,
            },
            {"AGY_PREVENT_SLEEP_COOLDOWN_SECONDS": "0"},
        )
        for _ in range(20):
            if not ps_mod.is_caffeinate_pid(pid):
                break
            time.sleep(0.05)
        self.assertFalse(ps_mod.is_caffeinate_pid(pid))


if __name__ == "__main__":
    unittest.main()
