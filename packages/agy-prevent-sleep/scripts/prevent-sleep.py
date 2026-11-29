#!/usr/bin/env python3
"""Prevent macOS idle sleep and AC DarkWake re-sleep while an Antigravity turn is active.

Compatible with macOS system Python (/usr/bin/python3, Python 3.9.6+) using only
the Python standard library.
"""

from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import time
from typing import Any, Dict, Iterator, NamedTuple, Optional, Tuple

DEFAULT_CAFFEINATE_BIN = "/usr/bin/caffeinate"
DEFAULT_PID_DIR = "/tmp/agy-prevent-sleep"
# Stop が呼ばれなかった場合（クラッシュ等）の自動解除上限（秒）
DEFAULT_TIMEOUT_SECONDS = 3600
# 既存 caffeinate を維持する経過時間しきい値（秒）
# TIMEOUT - REFRESH_INTERVAL が最低保証残り時間になる
DEFAULT_REFRESH_INTERVAL_SECONDS = 1200
# spawn-before-kill 時のオーバーラップ待機時間（秒）
DEFAULT_OVERLAP_SECONDS = 0.3
MAX_OVERLAP_SECONDS = 2.0

ENV_CAFFEINATE_BIN = "AGY_PREVENT_SLEEP_CAFFEINATE_BIN"
ENV_PID_DIR = "AGY_PREVENT_SLEEP_PID_DIR"
ENV_TIMEOUT_SECONDS = "AGY_PREVENT_SLEEP_TIMEOUT_SECONDS"
ENV_REFRESH_INTERVAL_SECONDS = "AGY_PREVENT_SLEEP_REFRESH_INTERVAL_SECONDS"
ENV_OVERLAP_SECONDS = "AGY_PREVENT_SLEEP_OVERLAP_SECONDS"


class Config(NamedTuple):
    caffeinate_bin: str
    pid_dir: Path
    timeout_seconds: int
    refresh_interval_seconds: int
    overlap_seconds: float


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
    if value < minimum:
        return minimum
    if value > maximum:
        return maximum
    return value


def load_config() -> Config:
    caffeinate_bin = (
        os.environ.get(ENV_CAFFEINATE_BIN, "").strip() or DEFAULT_CAFFEINATE_BIN
    )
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
    return Config(
        caffeinate_bin=caffeinate_bin,
        pid_dir=Path(pid_dir_str),
        timeout_seconds=timeout_seconds,
        refresh_interval_seconds=refresh_interval_seconds,
        overlap_seconds=overlap_seconds,
    )


def sanitize_id(raw_id: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_-]", "_", raw_id or "")
    return cleaned[:128] or "default"


def is_caffeinate_pid(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        out = subprocess.check_output(
            ["/bin/ps", "-p", str(pid), "-o", "stat=,comm="],
            stderr=subprocess.DEVNULL,
            text=True,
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


def read_pid_state(pid_file: Path) -> Optional[Tuple[int, float]]:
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
            return pid, started_at

        # 旧形式（PID 数値のみ）との後方互換
        pid = int(raw.splitlines()[0].strip())
        if pid <= 0:
            return None
        return pid, pid_file.stat().st_mtime
    except Exception:
        return None


def write_pid_state_atomic(pid_file: Path, pid: int, started_at: float) -> None:
    pid_file.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = pid_file.parent / f".{pid_file.name}.{os.getpid()}.tmp"
    payload = json.dumps({"pid": pid, "started_at": started_at}) + "\n"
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


def stop_caffeinate(conv_id: str, config: Config) -> None:
    pid_file = config.pid_dir / f"{conv_id}.pid"
    with conversation_lock(config.pid_dir, conv_id):
        state = read_pid_state(pid_file)
        if state is not None:
            _terminate_pid(state[0])
        try:
            pid_file.unlink()
        except OSError:
            pass


def start_or_refresh_caffeinate(conv_id: str, config: Config) -> None:
    if not os.path.exists(config.caffeinate_bin):
        return

    pid_file = config.pid_dir / f"{conv_id}.pid"
    with conversation_lock(config.pid_dir, conv_id):
        now = time.time()
        old_pid: Optional[int] = None
        state = read_pid_state(pid_file)
        if state is not None:
            existing_pid, started_at = state
            if is_caffeinate_pid(existing_pid):
                old_pid = existing_pid
                elapsed = now - started_at
                if 0.0 <= elapsed < config.refresh_interval_seconds:
                    return

        new_started_at = time.time()
        proc = subprocess.Popen(
            [
                config.caffeinate_bin,
                "-i",
                "-s",
                "-t",
                str(config.timeout_seconds),
            ],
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

        write_pid_state_atomic(pid_file, proc.pid, new_started_at)

        if old_pid is not None and old_pid != proc.pid:
            _terminate_pid(old_pid)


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
        if fully_idle or reason == "USER_CANCELED":
            stop_caffeinate(conv_id, cfg)
        else:
            start_or_refresh_caffeinate(conv_id, cfg)

    if event == "Stop":
        return {"decision": "stop"}
    return {}


def main() -> None:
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
