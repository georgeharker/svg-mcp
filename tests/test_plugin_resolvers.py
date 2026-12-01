"""The Pi and OpenCode plugins' svg-mcp resolvers, driven through their BUILT JavaScript
(plugins/*/dist, from `npm run build`) with stand-in binaries. Modelled on cribsheet's
tests/test_plugin_resolvers.py.

The rule every plugin shares (bin/svg-mcp for Claude Code): a checkout first; an explicit
version as given; an svg-mcp on PATH only if its --version is at least the plugin's pin;
then the pinned uvx, whose launched command falls back to the latest release with a
warning. Skipped when node or the build isn't there (CI doesn't build the plugins)."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import NotRequired, TypedDict

import pytest

ROOT = Path(__file__).resolve().parent.parent

# Pulls the resolver functions out of the built module and runs them with a controlled env
# (inRepoSource uses import.meta, so it is stubbed: no in-repo source).
HARNESS = r"""
import { readFileSync, existsSync } from "node:fs"
import { spawnSync, spawn } from "node:child_process"
const [file, flavour, pathDir, extraEnv, optsJson] = process.argv.slice(2)
const src = readFileSync(file, "utf8")
const pin = src.match(/const SVG_MCP_TOOL_VERSION = "([^"]*)"/)[1]
const launcher = src.match(/const PIN_LAUNCHER = (\[[\s\S]*?\]\.join\("\\n"\));\n/)[1]
const grab = (n) => src.match(new RegExp(`function ${n}\\([\\s\\S]*?\\n}\\n`))[0]
const names = ["onPath", "numericPrefix", "versionGe", "installedNewEnough", "uvxArgv",
  "resolveServeArgv"]
if (flavour === "pi") names.unshift("env")
const body = `const SVG_MCP_TOOL_VERSION = ${JSON.stringify(pin)};\n` +
  `const PIN_LAUNCHER = ${launcher};\nconst inRepoSource = () => undefined;\n` +
  names.map(grab).join("\n") + "\nreturn resolveServeArgv;"
const env = { PATH: `${pathDir}:/usr/bin:/bin`, ...JSON.parse(extraEnv) }
const resolve = flavour === "pi"
  ? new Function("spawnSync", "spawn", "existsSync", "process", body)(
      spawnSync, spawn, existsSync, { env })
  : new Function("spawnSync", "spawn", "existsSync", body)(spawnSync, spawn, existsSync)
const out = flavour === "pi" ? resolve("7731") : resolve(JSON.parse(optsJson), env, 7731)
console.log(JSON.stringify({ pin, ...out }))
"""

SERVE = ["--transport", "streamable-http", "--port", "7731"]
UVX_OK = 'echo "uvx $*"'
UVX_NO_PIN = 'case "$1" in svg-mcp@*) [ "$2" = --version ] && exit 1 ;; esac\necho "uvx $*"'
FLAVOURS = pytest.mark.parametrize("flavour", ["pi", "opencode"])


class Resolved(TypedDict):
    pin: str
    argv: list[str]
    missing: NotRequired[str]
    pinned: NotRequired[bool]


def _dist(flavour: str) -> Path:
    d = ROOT / "plugins" / flavour / "dist" / "index.js"
    if not shutil.which("node") or not d.exists():
        pytest.skip(f"node or the {flavour} plugin build is missing")
    return d


def _bins(tmp_path: Path, stubs: dict[str, str | None]) -> Path:
    bins = tmp_path / "bins"
    bins.mkdir(exist_ok=True)
    for name, script in stubs.items():
        target = bins / name
        target.unlink(missing_ok=True)
        if script is not None:
            target.write_text(f"#!/bin/sh\n{script}\n")
            target.chmod(0o755)
    return bins


def _resolve(
    tmp_path: Path,
    flavour: str,
    *,
    svg_mcp: str | None = None,
    uvx: str | None = UVX_OK,
    uv: str | None = None,
    env: dict[str, str] | None = None,
    opts: dict[str, str] | None = None,
) -> Resolved:
    bins = _bins(tmp_path, {"svg-mcp": svg_mcp, "uvx": uvx, "uv": uv})
    harness = tmp_path / "h.mjs"
    harness.write_text(HARNESS)
    done = subprocess.run(
        [
            "node",
            str(harness),
            str(_dist(flavour)),
            flavour,
            str(bins),
            json.dumps(env or {}),
            json.dumps(opts or {}),
        ],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    resolved: Resolved = json.loads(done.stdout)
    return resolved


@FLAVOURS
@pytest.mark.parametrize(
    ("svg_mcp", "on_path"),
    [
        (None, False),
        ("exit 3", False),
        ('echo "svg-mcp 0.1.0"', False),
        ('echo "not a version"', False),
        ('echo "svg-mcp {pin}"', True),
        ('echo "svg-mcp 99.0.0"', True),
    ],
    ids=["none", "broken", "too-old", "non-version", "equal", "newer"],
)
def test_an_installed_svg_mcp_only_when_new_enough(
    tmp_path: Path, flavour: str, svg_mcp: str | None, on_path: bool
) -> None:
    pin = _resolve(tmp_path, flavour)["pin"]
    out = _resolve(tmp_path, flavour, svg_mcp=svg_mcp and svg_mcp.replace("{pin}", pin))
    if on_path:
        assert out["argv"] == ["svg-mcp", *SERVE]
    else:
        assert out["argv"][:2] == ["sh", "-c"] and out["argv"][-5:] == [pin, *SERVE]


@FLAVOURS
def test_an_explicit_version_is_used_as_given(tmp_path: Path, flavour: str) -> None:
    out = _resolve(
        tmp_path, flavour, svg_mcp='echo "svg-mcp 99.0.0"', env={"SVG_MCP_VERSION": "0.11.2"}
    )
    assert out["argv"] == ["uvx", "svg-mcp@0.11.2", *SERVE]


def test_opencodes_version_option_is_used_as_given(tmp_path: Path) -> None:
    out = _resolve(tmp_path, "opencode", opts={"version": "0.11.1"})
    assert out["argv"] == ["uvx", "svg-mcp@0.11.1", *SERVE]


@FLAVOURS
def test_a_checkout_wins_when_uv_can_run_it(tmp_path: Path, flavour: str) -> None:
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    out = _resolve(tmp_path, flavour, uv="exit 0", env={"SVG_MCP_DEV": str(checkout)})
    assert out["argv"] == ["uv", "run", "--project", str(checkout), "svg-mcp", *SERVE]


@FLAVOURS
def test_a_checkout_without_uv_falls_through(tmp_path: Path, flavour: str) -> None:
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    out = _resolve(tmp_path, flavour, env={"SVG_MCP_DEV": str(checkout)})
    assert out["argv"][:2] == ["sh", "-c"]


@FLAVOURS
def test_no_svg_mcp_and_no_uvx_reports_uvx_missing(tmp_path: Path, flavour: str) -> None:
    out = _resolve(tmp_path, flavour, uvx=None)
    assert out.get("missing") == "uvx"


@FLAVOURS
@pytest.mark.parametrize(
    ("uvx", "picked", "warned"),
    [(UVX_OK, "uvx svg-mcp@", False), (UVX_NO_PIN, "uvx svg-mcp --transport", True)],
    ids=["pin-fetchable", "pin-unfetchable"],
)
def test_the_uvx_launch_falls_back_to_the_latest(
    tmp_path: Path, flavour: str, uvx: str, picked: str, warned: bool
) -> None:
    """The launched command runs the pin, or the latest with a warning when the pin can't
    be fetched; the arguments pass through."""
    argv = _resolve(tmp_path, flavour, uvx=uvx)["argv"]
    done = subprocess.run(
        argv,
        env={"PATH": f"{tmp_path / 'bins'}:/usr/bin:/bin"},
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    last = done.stdout.strip().splitlines()[-1]
    assert last.startswith(picked) and last.endswith(" ".join(SERVE))
    assert ("trying the latest release" in done.stderr) is warned


@FLAVOURS
def test_only_the_pinned_route_is_flagged_for_the_fallback_check(
    tmp_path: Path, flavour: str
) -> None:
    """The background fallback warning keys on an explicit `pinned` flag, not argv[0]."""
    assert _resolve(tmp_path, flavour).get("pinned") is True
    explicit = _resolve(tmp_path, flavour, env={"SVG_MCP_VERSION": "0.11.2"})
    assert "pinned" not in explicit
    installed = _resolve(tmp_path, flavour, svg_mcp='echo "svg-mcp 99.0.0"')
    assert "pinned" not in installed
