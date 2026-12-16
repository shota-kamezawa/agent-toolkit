#!/usr/bin/env python3
"""Prevent macOS display/idle sleep and AC DarkWake re-sleep while an Antigravity turn is active.

Also supports an OS-timer-aligned cooldown on Stop so that releasing caffeinate
after a long unattended turn does not trigger an immediate sleep, while exiting
early on manual screen lock or real user input.

Compatible with macOS system Python (/usr/bin/python3, Python 3.9.6+) using only
the Python standard library.
"""

import argparse
from contextlib import contextmanager
import ctypes
import fcntl
import json
import math
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import threading
import time
from typing import Any, Dict, Iterator, List, NamedTuple, Optional

DEFAULT_CAFFEINATE_BIN = "/usr/bin/caffeinate"
DEFAULT_PMSET_BIN = "/usr/bin/pmset"
DEFAULT_PID_DIR = "/tmp/agy-prevent-sleep"
# Stop が呼ばれなかった場合（クラッシュ等）の自動解除上限（秒）
DEFAULT_TIMEOUT_SECONDS = 3600
# 既存 caffeinate を維持する経過時間しきい値（秒）
# TIMEOUT - REFRESH_INTERVAL が最低保証残り時間になる
DEFAULT_REFRESH_INTERVAL_SECONDS = 1200
# spawn-before-kill 時のオーバーラップ待機時間（秒）
DEFAULT_OVERLAP_SECONDS = 0.3
MAX_OVERLAP_SECONDS = 2.0
# デフォルトでディスプレイ消灯・自動ロックも抑止する（-d）
DEFAULT_PREVENT_DISPLAY_SLEEP = True
# クールダウン監視ウォッチャーのポーリング間隔（秒）
DEFAULT_COOLDOWN_POLL_SECONDS = 2.0
MIN_COOLDOWN_POLL_SECONDS = 0.1
MAX_COOLDOWN_POLL_SECONDS = 30.0
# pmset -g 自動取得時の安全上限（24時間）
MAX_AUTO_COOLDOWN_SECONDS = 86400
# ウォッチャーのハード上限バッファ（秒）
WATCHER_HARD_LIMIT_BUFFER_SECONDS = 5.0
# HID アイドル時間リセット検知時の時計誤差マージン（秒）
IDLE_RESET_MARGIN_SECONDS = 0.15
IDLE_RESET_MIN_ELAPSED_SECONDS = 0.5
# 外部コマンド（ps / pmset）のタイムアウト（秒）
SUBPROCESS_CHECK_TIMEOUT_SECONDS = 1.5

PHASE_ACTIVE = "active"
PHASE_COOLDOWN = "cooldown"
WATCH_COOLDOWN_FLAG = "--watch-cooldown"

ENV_CAFFEINATE_BIN = "AGY_PREVENT_SLEEP_CAFFEINATE_BIN"
ENV_PMSET_BIN = "AGY_PREVENT_SLEEP_PMSET_BIN"
ENV_PID_DIR = "AGY_PREVENT_SLEEP_PID_DIR"
ENV_TIMEOUT_SECONDS = "AGY_PREVENT_SLEEP_TIMEOUT_SECONDS"
ENV_REFRESH_INTERVAL_SECONDS = "AGY_PREVENT_SLEEP_REFRESH_INTERVAL_SECONDS"
ENV_OVERLAP_SECONDS = "AGY_PREVENT_SLEEP_OVERLAP_SECONDS"
ENV_PREVENT_DISPLAY_SLEEP = "AGY_PREVENT_SLEEP_PREVENT_DISPLAY_SLEEP"
ENV_COOLDOWN_SECONDS = "AGY_PREVENT_SLEEP_COOLDOWN_SECONDS"
ENV_COOLDOWN_POLL_SECONDS = "AGY_PREVENT_SLEEP_COOLDOWN_POLL_SECONDS"

_CF_STRING_ENCODING_UTF8 = 0x08000100
_CG_EVENT_SOURCE_COMBINED_SESSION_STATE = 0
_CG_ANY_INPUT_EVENT_TYPE = 0xFFFFFFFF

_MACOS_FRAMEWORKS: Optional[Dict[str, Any]] = None
_MACOS_FRAMEWORKS_INITIALIZED = False


class Config(NamedTuple):
    caffeinate_bin: str
    pid_dir: Path
    timeout_seconds: int
    refresh_interval_seconds: int
    overlap_seconds: float
    prevent_display_sleep: bool = DEFAULT_PREVENT_DISPLAY_SLEEP
    cooldown_seconds: Optional[int] = None
    pmset_bin: str = DEFAULT_PMSET_BIN
    cooldown_poll_seconds: float = DEFAULT_COOLDOWN_POLL_SECONDS


class PidState(NamedTuple):
    pid: int
    started_at: float
    phase: str = PHASE_ACTIVE
    watcher_pid: Optional[int] = None


def _parse_int_env(name: str, default: int, minimum: int) -> int:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        value = int(raw.strip())
    except ValueError:
        return default
    if value < minimum:
        return default
    return value


def _parse_float_env(
    name: str, default: float, minimum: float, maximum: float
) -> float:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        value = float(raw.strip())
    except ValueError:
        return default
    if not math.isfinite(value):
        return default
    if value < minimum:
        return minimum
    if value > maximum:
        return maximum
    return value


def _parse_bool_env(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    lowered = raw.strip().lower()
    if lowered in ("1", "true", "yes", "on"):
        return True
    if lowered in ("0", "false", "no", "off"):
        return False
    return default


def _parse_cooldown_env(name: str) -> Optional[int]:
    """Parse cooldown seconds env var.

    Returns None for 'auto' (default), 0 to disable cooldown, or a positive int.
    """
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return None
    cleaned = raw.strip().lower()
    if cleaned == "auto":
        return None
    try:
        value = int(cleaned)
    except ValueError:
        return None
    if value < 0:
        return None
    return value


def load_config() -> Config:
    caffeinate_bin = (
        os.environ.get(ENV_CAFFEINATE_BIN, "").strip() or DEFAULT_CAFFEINATE_BIN
    )
    pmset_bin = os.environ.get(ENV_PMSET_BIN, "").strip() or DEFAULT_PMSET_BIN
    pid_dir_str = os.environ.get(ENV_PID_DIR, "").strip() or DEFAULT_PID_DIR
    timeout_seconds = _parse_int_env(
        ENV_TIMEOUT_SECONDS, DEFAULT_TIMEOUT_SECONDS, minimum=1
    )
    refresh_interval_seconds = _parse_int_env(
        ENV_REFRESH_INTERVAL_SECONDS, DEFAULT_REFRESH_INTERVAL_SECONDS, minimum=0
    )
    if refresh_interval_seconds >= timeout_seconds:
        refresh_interval_seconds = timeout_seconds // 3
    overlap_seconds = _parse_float_env(
        ENV_OVERLAP_SECONDS,
        DEFAULT_OVERLAP_SECONDS,
        minimum=0.0,
        maximum=MAX_OVERLAP_SECONDS,
    )
    prevent_display_sleep = _parse_bool_env(
        ENV_PREVENT_DISPLAY_SLEEP, DEFAULT_PREVENT_DISPLAY_SLEEP
    )
    cooldown_seconds = _parse_cooldown_env(ENV_COOLDOWN_SECONDS)
    cooldown_poll_seconds = _parse_float_env(
        ENV_COOLDOWN_POLL_SECONDS,
        DEFAULT_COOLDOWN_POLL_SECONDS,
        minimum=MIN_COOLDOWN_POLL_SECONDS,
        maximum=MAX_COOLDOWN_POLL_SECONDS,
    )
    return Config(
        caffeinate_bin=caffeinate_bin,
        pid_dir=Path(pid_dir_str),
        timeout_seconds=timeout_seconds,
        refresh_interval_seconds=refresh_interval_seconds,
        overlap_seconds=overlap_seconds,
        prevent_display_sleep=prevent_display_sleep,
        cooldown_seconds=cooldown_seconds,
        pmset_bin=pmset_bin,
        cooldown_poll_seconds=cooldown_poll_seconds,
    )


def sanitize_id(raw_id: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_-]", "_", raw_id or "")
    return cleaned[:128] or "default"


def build_caffeinate_command(config: Config, timeout_seconds: int) -> List[str]:
    cmd = [config.caffeinate_bin]
    if config.prevent_display_sleep:
        cmd.append("-d")
    cmd.extend(["-i", "-s", "-t", str(timeout_seconds)])
    return cmd


def _load_macos_frameworks() -> Optional[Dict[str, Any]]:
    global _MACOS_FRAMEWORKS, _MACOS_FRAMEWORKS_INITIALIZED
    if _MACOS_FRAMEWORKS_INITIALIZED:
        return _MACOS_FRAMEWORKS
    _MACOS_FRAMEWORKS_INITIALIZED = True
    if sys.platform != "darwin":
        return None
    try:
        cf = ctypes.CDLL(
            "/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation"
        )
        cg = ctypes.CDLL(
            "/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics"
        )

        cf.CFStringCreateWithCString.argtypes = [
            ctypes.c_void_p,
            ctypes.c_char_p,
            ctypes.c_uint32,
        ]
        cf.CFStringCreateWithCString.restype = ctypes.c_void_p
        cf.CFDictionaryGetValue.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        cf.CFDictionaryGetValue.restype = ctypes.c_void_p
        cf.CFBooleanGetValue.argtypes = [ctypes.c_void_p]
        cf.CFBooleanGetValue.restype = ctypes.c_bool
        cf.CFRelease.argtypes = [ctypes.c_void_p]
        cf.CFRelease.restype = None

        cg.CGMainDisplayID.argtypes = []
        cg.CGMainDisplayID.restype = ctypes.c_uint32
        cg.CGDisplayIsAsleep.argtypes = [ctypes.c_uint32]
        cg.CGDisplayIsAsleep.restype = ctypes.c_int
        cg.CGSessionCopyCurrentDictionary.argtypes = []
        cg.CGSessionCopyCurrentDictionary.restype = ctypes.c_void_p
        cg.CGEventSourceSecondsSinceLastEventType.argtypes = [
            ctypes.c_int32,
            ctypes.c_uint32,
        ]
        cg.CGEventSourceSecondsSinceLastEventType.restype = ctypes.c_double

        _MACOS_FRAMEWORKS = {"cf": cf, "cg": cg}
    except Exception:
        _MACOS_FRAMEWORKS = None
    return _MACOS_FRAMEWORKS


def is_display_asleep() -> bool:
    fw = _load_macos_frameworks()
    if fw is None:
        return False
    try:
        cg = fw["cg"]
        display_id = int(cg.CGMainDisplayID())
        if display_id == 0:
            return False
        return bool(cg.CGDisplayIsAsleep(display_id))
    except Exception:
        return False


def is_screen_locked() -> bool:
    fw = _load_macos_frameworks()
    if fw is None:
        return False
    cf = fw["cf"]
    cg = fw["cg"]
    session_dict = None
    key = None
    try:
        session_dict = cg.CGSessionCopyCurrentDictionary()
        if not session_dict:
            return False
        key = cf.CFStringCreateWithCString(
            None, b"CGSSessionScreenIsLocked", _CF_STRING_ENCODING_UTF8
        )
        if not key:
            return False
        val = cf.CFDictionaryGetValue(session_dict, key)
        if not val:
            return False
        return bool(cf.CFBooleanGetValue(val))
    except Exception:
        return False
    finally:
        if key:
            try:
                cf.CFRelease(key)
            except Exception:
                pass
        if session_dict:
            try:
                cf.CFRelease(session_dict)
            except Exception:
                pass


def is_screen_locked_or_asleep() -> bool:
    return is_screen_locked() or is_display_asleep()


def get_hid_idle_seconds() -> Optional[float]:
    fw = _load_macos_frameworks()
    if fw is None:
        return None
    try:
        cg = fw["cg"]
        idle = float(
            cg.CGEventSourceSecondsSinceLastEventType(
                _CG_EVENT_SOURCE_COMBINED_SESSION_STATE,
                _CG_ANY_INPUT_EVENT_TYPE,
            )
        )
        if not math.isfinite(idle) or idle < 0.0:
            return None
        return idle
    except Exception:
        return None


def is_user_interacted(
    initial_idle: Optional[float],
    current_idle: Optional[float],
    elapsed: float,
) -> bool:
    """Return True if real HID input occurred after cooldown watching began."""
    if current_idle is None or not math.isfinite(current_idle) or current_idle < 0.0:
        return False
    if (
        initial_idle is not None
        and math.isfinite(initial_idle)
        and (current_idle + IDLE_RESET_MARGIN_SECONDS) < initial_idle
    ):
        return True
    if (
        elapsed >= IDLE_RESET_MIN_ELAPSED_SECONDS
        and (current_idle + IDLE_RESET_MARGIN_SECONDS) < elapsed
    ):
        return True
    return False


def parse_pmset_cooldown_seconds(output: str) -> Optional[int]:
    """Parse `pmset -g` output and return cooldown seconds based on displaysleep/sleep."""
    lines = output.splitlines()
    start_idx = 0
    for idx, line in enumerate(lines):
        if "currently in use" in line.lower():
            start_idx = idx + 1
            break

    displaysleep_min: Optional[int] = None
    sleep_min: Optional[int] = None
    for line in lines[start_idx:]:
        m_disp = re.match(r"^\s*displaysleep\s+(\d+)\b", line)
        if m_disp:
            displaysleep_min = int(m_disp.group(1))
            continue
        m_sleep = re.match(r"^\s*sleep\s+(\d+)\b", line)
        if m_sleep:
            sleep_min = int(m_sleep.group(1))

    if displaysleep_min is not None and displaysleep_min > 0:
        return min(displaysleep_min * 60, MAX_AUTO_COOLDOWN_SECONDS)
    if sleep_min is not None and sleep_min > 0:
        return min(sleep_min * 60, MAX_AUTO_COOLDOWN_SECONDS)
    if displaysleep_min == 0 or sleep_min == 0:
        return 0
    return None


def get_pmset_cooldown_seconds(pmset_bin: str = DEFAULT_PMSET_BIN) -> int:
    if not pmset_bin or not os.path.exists(pmset_bin):
        return 0
    try:
        out = subprocess.check_output(
            [pmset_bin, "-g"],
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=SUBPROCESS_CHECK_TIMEOUT_SECONDS,
        )
    except Exception:
        return 0
    parsed = parse_pmset_cooldown_seconds(out)
    return parsed if parsed is not None else 0


def resolve_cooldown_seconds(config: Config) -> int:
    if config.cooldown_seconds is not None:
        return max(0, config.cooldown_seconds)
    return get_pmset_cooldown_seconds(config.pmset_bin)


def is_caffeinate_pid(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        out = subprocess.check_output(
            ["/bin/ps", "-p", str(pid), "-o", "stat=,comm="],
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=SUBPROCESS_CHECK_TIMEOUT_SECONDS,
        ).strip()
        if not out:
            return False
        parts = out.split(None, 1)
        if len(parts) != 2:
            return False
        stat, comm = parts[0], parts[1].strip()
        if stat.startswith("Z"):
            return False
        return os.path.basename(comm) == "caffeinate"
    except Exception:
        return False


def is_watcher_pid(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        out = subprocess.check_output(
            ["/bin/ps", "-p", str(pid), "-o", "stat=,args="],
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=SUBPROCESS_CHECK_TIMEOUT_SECONDS,
        ).strip()
        if not out:
            return False
        parts = out.split(None, 1)
        if len(parts) != 2:
            return False
        stat, args = parts[0], parts[1]
        if stat.startswith("Z"):
            return False
        script_name = os.path.basename(__file__)
        return WATCH_COOLDOWN_FLAG in args and (
            script_name in args or "prevent-sleep.py" in args
        )
    except Exception:
        return False


def read_pid_state(pid_file: Path) -> Optional[PidState]:
    if not pid_file.exists():
        return None
    try:
        raw = pid_file.read_text(encoding="utf-8").strip()
        if not raw:
            return None
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            data = None

        if isinstance(data, dict):
            pid = int(data.get("pid", 0))
            if pid <= 0:
                return None
            started_raw = data.get("started_at")
            if isinstance(started_raw, (int, float)):
                started_at = float(started_raw)
            else:
                started_at = pid_file.stat().st_mtime
            raw_phase = data.get("phase")
            phase = (
                raw_phase
                if raw_phase in (PHASE_ACTIVE, PHASE_COOLDOWN)
                else PHASE_ACTIVE
            )
            raw_watcher = data.get("watcher_pid")
            watcher_pid: Optional[int] = None
            if isinstance(raw_watcher, int) and not isinstance(raw_watcher, bool):
                if raw_watcher > 0:
                    watcher_pid = raw_watcher
            return PidState(
                pid=pid,
                started_at=started_at,
                phase=phase,
                watcher_pid=watcher_pid,
            )

        # 旧形式（PID 数値のみ）との後方互換
        pid = int(raw.splitlines()[0].strip())
        if pid <= 0:
            return None
        return PidState(
            pid=pid,
            started_at=pid_file.stat().st_mtime,
            phase=PHASE_ACTIVE,
            watcher_pid=None,
        )
    except Exception:
        return None


def write_pid_state_atomic(
    pid_file: Path,
    pid: int,
    started_at: float,
    phase: str = PHASE_ACTIVE,
    watcher_pid: Optional[int] = None,
) -> None:
    pid_file.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = pid_file.parent / f".{pid_file.name}.{os.getpid()}.tmp"
    record: Dict[str, Any] = {
        "pid": pid,
        "started_at": started_at,
        "phase": phase,
        "watcher_pid": watcher_pid,
    }
    payload = json.dumps(record) + "\n"
    fd = -1
    try:
        fd = os.open(
            str(tmp_path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600
        )
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            fd = -1
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(str(tmp_path), str(pid_file))
    except Exception:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass
        try:
            tmp_path.unlink()
        except OSError:
            pass
        raise


@contextmanager
def conversation_lock(pid_dir: Path, conv_id: str) -> Iterator[None]:
    pid_dir.mkdir(parents=True, exist_ok=True)
    lock_file = pid_dir / f"{conv_id}.lock"
    fd = os.open(str(lock_file), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def _terminate_pid(pid: int) -> None:
    if pid > 0 and is_caffeinate_pid(pid):
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass


def _terminate_watcher_pid(pid: Optional[int]) -> None:
    if pid is not None and pid > 0 and pid != os.getpid() and is_watcher_pid(pid):
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass


def _unlink_quietly(path: Path) -> None:
    try:
        path.unlink()
    except OSError:
        pass


def stop_caffeinate(conv_id: str, config: Config) -> None:
    pid_file = config.pid_dir / f"{conv_id}.pid"
    with conversation_lock(config.pid_dir, conv_id):
        state = read_pid_state(pid_file)
        if state is not None:
            _terminate_watcher_pid(state.watcher_pid)
            _terminate_pid(state.pid)
        _unlink_quietly(pid_file)


def start_or_refresh_caffeinate(conv_id: str, config: Config) -> None:
    if not os.path.exists(config.caffeinate_bin):
        return

    pid_file = config.pid_dir / f"{conv_id}.pid"
    with conversation_lock(config.pid_dir, conv_id):
        now = time.time()
        old_pid: Optional[int] = None
        old_watcher_pid: Optional[int] = None
        state = read_pid_state(pid_file)
        if state is not None:
            old_watcher_pid = state.watcher_pid
            if is_caffeinate_pid(state.pid):
                old_pid = state.pid
                elapsed = now - state.started_at
                if (
                    state.phase == PHASE_ACTIVE
                    and 0.0 <= elapsed < config.refresh_interval_seconds
                ):
                    if old_watcher_pid is not None:
                        _terminate_watcher_pid(old_watcher_pid)
                    return

        new_started_at = time.time()
        proc = subprocess.Popen(
            build_caffeinate_command(config, config.timeout_seconds),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
            close_fds=True,
        )

        if config.overlap_seconds > 0.0:
            time.sleep(config.overlap_seconds)

        if proc.poll() is not None:
            return

        write_pid_state_atomic(
            pid_file,
            proc.pid,
            new_started_at,
            phase=PHASE_ACTIVE,
            watcher_pid=None,
        )

        _terminate_watcher_pid(old_watcher_pid)
        if old_pid is not None and old_pid != proc.pid:
            _terminate_pid(old_pid)


def _spawn_cooldown_watcher(
    conv_id: str,
    target_pid: int,
    cooldown_seconds: int,
    config: Config,
) -> Optional[int]:
    try:
        proc = subprocess.Popen(
            [
                sys.executable,
                os.path.abspath(__file__),
                WATCH_COOLDOWN_FLAG,
                "--conv-id",
                conv_id,
                "--target-pid",
                str(target_pid),
                "--max-seconds",
                str(cooldown_seconds),
                "--pid-dir",
                str(config.pid_dir),
                "--poll-seconds",
                str(config.cooldown_poll_seconds),
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
            close_fds=True,
        )
        return proc.pid
    except Exception:
        return None


def stop_or_cooldown_caffeinate(conv_id: str, config: Config) -> None:
    cooldown_seconds = resolve_cooldown_seconds(config)
    if (
        cooldown_seconds <= 0
        or not os.path.exists(config.caffeinate_bin)
        or is_screen_locked_or_asleep()
    ):
        stop_caffeinate(conv_id, config)
        return

    pid_file = config.pid_dir / f"{conv_id}.pid"
    with conversation_lock(config.pid_dir, conv_id):
        state = read_pid_state(pid_file)
        if state is None or not is_caffeinate_pid(state.pid):
            if state is not None:
                _terminate_watcher_pid(state.watcher_pid)
            _unlink_quietly(pid_file)
            return

        if is_screen_locked_or_asleep():
            _terminate_watcher_pid(state.watcher_pid)
            _terminate_pid(state.pid)
            _unlink_quietly(pid_file)
            return

        if (
            state.phase == PHASE_COOLDOWN
            and state.watcher_pid is not None
            and is_watcher_pid(state.watcher_pid)
        ):
            return

        old_pid = state.pid
        old_watcher_pid = state.watcher_pid

        new_started_at = time.time()
        proc = subprocess.Popen(
            build_caffeinate_command(config, cooldown_seconds),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
            close_fds=True,
        )

        if config.overlap_seconds > 0.0:
            time.sleep(config.overlap_seconds)

        if proc.poll() is not None:
            _terminate_watcher_pid(old_watcher_pid)
            _terminate_pid(old_pid)
            _unlink_quietly(pid_file)
            return

        # 切り替え隙間（overlap 待機中）の手動ロック・画面消灯を回収
        if is_screen_locked_or_asleep():
            _terminate_watcher_pid(old_watcher_pid)
            _terminate_pid(proc.pid)
            if old_pid != proc.pid:
                _terminate_pid(old_pid)
            _unlink_quietly(pid_file)
            return

        # ウォッチャー起動前に PID ファイルを cooldown 状態へ更新してレースを防止
        write_pid_state_atomic(
            pid_file,
            proc.pid,
            new_started_at,
            phase=PHASE_COOLDOWN,
            watcher_pid=None,
        )

        watcher_pid = _spawn_cooldown_watcher(
            conv_id, proc.pid, cooldown_seconds, config
        )
        if watcher_pid is not None:
            write_pid_state_atomic(
                pid_file,
                proc.pid,
                new_started_at,
                phase=PHASE_COOLDOWN,
                watcher_pid=watcher_pid,
            )

        if old_watcher_pid is not None and old_watcher_pid != watcher_pid:
            _terminate_watcher_pid(old_watcher_pid)
        if old_pid != proc.pid:
            _terminate_pid(old_pid)


def _release_cooldown_if_current(
    pid_dir: Path, conv_id: str, target_pid: int
) -> bool:
    pid_file = pid_dir / f"{conv_id}.pid"
    with conversation_lock(pid_dir, conv_id):
        state = read_pid_state(pid_file)
        if (
            state is None
            or state.pid != target_pid
            or state.phase != PHASE_COOLDOWN
        ):
            return False
        _terminate_pid(target_pid)
        _unlink_quietly(pid_file)
        return True


def watch_cooldown(
    conv_id: str,
    target_pid: int,
    max_seconds: int,
    pid_dir: Path,
    poll_seconds: float,
) -> None:
    stop_event = threading.Event()

    def _handle_stop_signal(_signum: int, _frame: Any) -> None:
        stop_event.set()

    try:
        signal.signal(signal.SIGTERM, _handle_stop_signal)
        signal.signal(signal.SIGINT, _handle_stop_signal)
    except Exception:
        pass

    pid_file = pid_dir / f"{conv_id}.pid"
    watch_started = time.monotonic()
    initial_idle = get_hid_idle_seconds()
    deadline = (
        watch_started
        + max(1.0, float(max_seconds))
        + WATCHER_HARD_LIMIT_BUFFER_SECONDS
    )
    poll = min(
        max(poll_seconds, MIN_COOLDOWN_POLL_SECONDS),
        MAX_COOLDOWN_POLL_SECONDS,
    )

    while not stop_event.is_set():
        if not is_caffeinate_pid(target_pid):
            _release_cooldown_if_current(pid_dir, conv_id, target_pid)
            return

        state = read_pid_state(pid_file)
        if (
            state is None
            or state.pid != target_pid
            or state.phase != PHASE_COOLDOWN
        ):
            return

        now_mono = time.monotonic()
        elapsed = now_mono - watch_started

        if is_screen_locked_or_asleep():
            _release_cooldown_if_current(pid_dir, conv_id, target_pid)
            return

        current_idle = get_hid_idle_seconds()
        if is_user_interacted(initial_idle, current_idle, elapsed):
            _release_cooldown_if_current(pid_dir, conv_id, target_pid)
            return

        if now_mono >= deadline:
            _release_cooldown_if_current(pid_dir, conv_id, target_pid)
            return

        remaining = deadline - now_mono
        stop_event.wait(min(poll, max(0.05, remaining)))


def handle_payload(
    payload: Dict[str, Any], config: Optional[Config] = None
) -> Dict[str, Any]:
    cfg = config if config is not None else load_config()
    event = str(payload.get("hookEventName", ""))
    conv_id = sanitize_id(str(payload.get("conversationId", "")))

    if event == "PreInvocation":
        start_or_refresh_caffeinate(conv_id, cfg)
    elif event == "Stop":
        fully_idle = bool(payload.get("fullyIdle", True))
        reason = str(payload.get("terminationReason", ""))
        if reason == "USER_CANCELED":
            stop_caffeinate(conv_id, cfg)
        elif fully_idle:
            stop_or_cooldown_caffeinate(conv_id, cfg)
        else:
            start_or_refresh_caffeinate(conv_id, cfg)

    if event == "Stop":
        return {"decision": "stop"}
    return {}


def _parse_watcher_args(argv: List[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument(WATCH_COOLDOWN_FLAG, action="store_true")
    parser.add_argument("--conv-id", required=True)
    parser.add_argument("--target-pid", type=int, required=True)
    parser.add_argument("--max-seconds", type=int, required=True)
    parser.add_argument("--pid-dir", required=True)
    parser.add_argument(
        "--poll-seconds", type=float, default=DEFAULT_COOLDOWN_POLL_SECONDS
    )
    return parser.parse_args(argv)


def main(argv: Optional[List[str]] = None) -> None:
    args = sys.argv[1:] if argv is None else argv
    if WATCH_COOLDOWN_FLAG in args:
        try:
            parsed = _parse_watcher_args(args)
            watch_cooldown(
                conv_id=sanitize_id(parsed.conv_id),
                target_pid=parsed.target_pid,
                max_seconds=parsed.max_seconds,
                pid_dir=Path(parsed.pid_dir),
                poll_seconds=parsed.poll_seconds,
            )
        except Exception:
            pass
        return

    event = ""
    response: Dict[str, Any] = {}
    try:
        raw = sys.stdin.read()
        payload = json.loads(raw) if raw.strip() else {}
        if isinstance(payload, dict):
            event = str(payload.get("hookEventName", ""))
            response = handle_payload(payload)
    except Exception:
        if event == "Stop":
            response = {"decision": "stop"}
        else:
            response = {}

    print(json.dumps(response))


if __name__ == "__main__":
    main()
