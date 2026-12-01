"""The Claude SessionStart hook always exits 0 with exactly one JSON object.

Claude Code documents SessionStart hook JSON as processed only on exit 0, so an abort under
`set -e` must not change the exit status or lose the directive: the EXIT trap emits the
payload and reports the abort in its systemMessage (same as cribsheet's hook).
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

HOOK = Path(__file__).resolve().parents[1] / "plugins" / "claude" / "hooks" / "session-start.sh"


def _exit_handling() -> str:
    """The hook's warning, emit and exit-trap code, cut from the hook itself."""
    text = HOOK.read_text()
    start = text.index('_warnings=""')
    end = text.index("trap _on_exit EXIT") + len("trap _on_exit EXIT")
    return text[start:end]


def _run(body: str, tmp_path: Path) -> subprocess.CompletedProcess[str]:
    (tmp_path / "instructions.txt").write_text("# Diagrams & SVGs (svg-mcp)\nthe directive\n")
    script = f'set -euo pipefail\ndir="{tmp_path}"\n{_exit_handling()}\n{body}\n'
    return subprocess.run(
        ["bash", "-c", script],
        capture_output=True,
        text=True,
        env={"PATH": "/usr/bin:/bin"},
        timeout=30,
        check=False,
    )


pytestmark = pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")


def test_an_abort_still_exits_0_with_the_directive_and_a_message(tmp_path: Path) -> None:
    done = _run("false", tmp_path)
    assert done.returncode == 0, done.stderr
    payload = json.loads(done.stdout)  # exactly one JSON object
    assert payload["hookSpecificOutput"]["additionalContext"].startswith("# Diagrams & SVGs")
    assert "session-start aborted (exit 1)" in payload["systemMessage"]


def test_a_normal_run_exits_0_with_no_message(tmp_path: Path) -> None:
    done = _run("true", tmp_path)
    assert done.returncode == 0, done.stderr
    payload = json.loads(done.stdout)
    assert payload["hookSpecificOutput"]["hookEventName"] == "SessionStart"
    assert "systemMessage" not in payload


def test_an_explicit_nonzero_exit_is_also_reported(tmp_path: Path) -> None:
    done = _run("exit 3", tmp_path)
    assert done.returncode == 0
    assert "(exit 3)" in json.loads(done.stdout)["systemMessage"]


def _launch_block() -> str:
    """The hook's _bounded helper and its launch block (sharedserver + bin/svg-mcp)."""
    text = HOOK.read_text()
    bounded = text[text.index("_bounded() {") : text.index("\n}\n", text.index("_bounded() {")) + 3]
    launch = text[text.index('ss="$dir/bin/sharedserver"') :]
    return bounded + "\n" + launch


def _run_launch(tmp_path: Path, check_rc: int, route: str) -> tuple[dict[str, object], str]:
    """Run the launch block with a stand-in sharedserver (whose `check` exits *check_rc*)
    and a stand-in launcher (whose probe mode prints *route*). Returns the payload and
    the sharedserver call log."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "calls.log"
    ss = bin_dir / "sharedserver"
    ss.write_text(f'#!/bin/sh\necho "$*" >> "{log}"\n[ "$1" = check ] && exit {check_rc}\nexit 0\n')
    launcher = bin_dir / "svg-mcp"
    launcher.write_text(
        f'#!/bin/sh\n[ -n "$SVG_MCP_LAUNCHER_PROBE" ] && echo {route} && exit 0\nexit 0\n'
    )
    for f in (ss, launcher):
        f.chmod(0o755)
    done = _run(f"NAME=svg-mcp\nPORT=7731\n{_launch_block()}", tmp_path)
    assert done.returncode == 0, done.stderr
    calls = log.read_text() if log.exists() else ""
    return json.loads(done.stdout), calls


@pytest.mark.parametrize("check_rc", [0, 1], ids=["active", "grace"])
def test_attaching_to_a_running_server_skips_the_probe(tmp_path: Path, check_rc: int) -> None:
    payload, calls = _run_launch(tmp_path, check_rc, "latest")
    assert "systemMessage" not in payload  # the probe never ran, so no fallback warning
    assert "use svg-mcp" in calls


def test_starting_on_the_pin_says_nothing(tmp_path: Path) -> None:
    payload, calls = _run_launch(tmp_path, 2, "pinned")
    assert "systemMessage" not in payload
    assert "use svg-mcp" in calls and "bin/svg-mcp --transport streamable-http" in calls


def test_starting_on_the_latest_warns_and_still_launches(tmp_path: Path) -> None:
    payload, calls = _run_launch(tmp_path, 2, "latest")
    assert "trying the latest release" in str(payload["systemMessage"])
    assert "use svg-mcp" in calls


def test_nothing_runnable_warns_and_does_not_launch(tmp_path: Path) -> None:
    payload, calls = _run_launch(tmp_path, 2, "none")
    assert "no uvx to fetch one" in str(payload["systemMessage"])
    assert "use svg-mcp" not in calls


def test_a_slow_probe_does_not_stall_session_start(tmp_path: Path) -> None:
    """The fallback probe is bounded at 5 s, as cribsheet's: a cold fetch must not hold up
    the session. Timing out means no warning, and the launch still happens."""
    import time

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "calls.log"
    ss = bin_dir / "sharedserver"
    ss.write_text(f'#!/bin/sh\necho "$*" >> "{log}"\n[ "$1" = check ] && exit 2\nexit 0\n')
    launcher = bin_dir / "svg-mcp"
    launcher.write_text('#!/bin/sh\n[ -n "$SVG_MCP_LAUNCHER_PROBE" ] && exec sleep 60\nexit 0\n')
    for f in (ss, launcher):
        f.chmod(0o755)
    start = time.monotonic()
    done = _run(f"NAME=svg-mcp\nPORT=7731\n{_launch_block()}", tmp_path)
    assert time.monotonic() - start < 15
    assert done.returncode == 0
    assert "systemMessage" not in json.loads(done.stdout)
    assert "use svg-mcp" in log.read_text()
