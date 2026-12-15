"""The launcher's supervision, with small stand-in processes."""

import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX signals")

_CHILD = "import os, pathlib, time; pathlib.Path({path!r}).write_text(str(os.getpid())); {then}"


def child(pid_file: Path, then: str = "time.sleep(60)") -> list[str]:
    return [sys.executable, "-c", _CHILD.format(path=str(pid_file), then=then)]


def launch(preparation: list[list[str]], services: list[list[str]]) -> subprocess.Popen[bytes]:
    code = (
        "import sys; from app.demo.__main__ import run; "
        f"sys.exit(run({preparation!r}, {services!r}))"
    )
    return subprocess.Popen([sys.executable, "-c", code], cwd=ROOT)  # noqa: S603


def wait_for(*files: Path) -> list[int]:
    deadline = time.monotonic() + 10
    while not all(f.exists() and f.read_text() for f in files):
        assert time.monotonic() < deadline, "the children did not start"
        time.sleep(0.05)
    return [int(f.read_text()) for f in files]


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


@pytest.mark.parametrize("failing", [0, 1], ids=["api", "worker"])
@pytest.mark.parametrize("status", [0, 3])
def test_either_service_exiting_stops_the_other(tmp_path: Path, failing: int, status: int) -> None:
    files = [tmp_path / "api", tmp_path / "worker"]
    services = [child(files[0]), child(files[1])]
    services[failing] = child(files[failing], f"time.sleep(1); raise SystemExit({status})")

    process = launch([], services)
    pids = wait_for(*files)

    assert process.wait(timeout=20) == 1
    assert not any(alive(pid) for pid in pids)


@pytest.mark.parametrize("signum", [signal.SIGTERM, signal.SIGINT])
def test_a_stop_request_stops_both_with_status_0(tmp_path: Path, signum: signal.Signals) -> None:
    files = [tmp_path / "api", tmp_path / "worker"]
    process = launch([], [child(f) for f in files])
    pids = wait_for(*files)

    process.send_signal(signum)

    assert process.wait(timeout=20) == 0
    assert not any(alive(pid) for pid in pids)


def test_a_failed_preparation_starts_nothing(tmp_path: Path) -> None:
    started = tmp_path / "api"
    failing = [sys.executable, "-c", "raise SystemExit(5)"]

    process = launch([failing], [child(started)])

    assert process.wait(timeout=20) == 5
    assert not started.exists()


def test_refuses_to_start_outside_demo_mode() -> None:
    result = subprocess.run(
        [sys.executable, "-m", "app.demo"],
        cwd=ROOT,
        env=os.environ | {"DEMO_MODE": "false"},
        capture_output=True,
        timeout=30,
    )

    assert result.returncode == 1
    assert b"DEMO_MODE" in result.stderr
