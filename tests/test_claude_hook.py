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
