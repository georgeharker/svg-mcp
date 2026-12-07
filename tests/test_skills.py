"""The svg-authoring skill: served over MCP (SEP-2640 resources + skills/list) and installed by
the standalone installer under mcp-combiner's skills-distribution contract."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from fastmcp import Client
from fastmcp.skills import SkillsClientExtension

from svg_mcp import __version__, skill_install
from svg_mcp.server import _INSTRUCTIONS, mcp

SKILL = "svg-authoring"


@pytest.fixture()
def homes(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """Point both install targets into a throwaway home."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    return tmp_path


# --- served over MCP ------------------------------------------------------------


def test_the_skill_is_served_as_resources() -> None:
    async def scenario() -> tuple[list[str], str, str]:
        async with Client(mcp) as client:
            uris = [str(r.uri) for r in await client.list_resources()]
            skill_md = await client.read_resource(f"skill://{SKILL}/SKILL.md")
            manifest = await client.read_resource(f"skill://{SKILL}/_manifest")
        return uris, getattr(skill_md[0], "text", ""), getattr(manifest[0], "text", "")

    uris, skill_md, manifest = asyncio.run(scenario())
    assert f"skill://{SKILL}/SKILL.md" in uris
    assert f"skill://{SKILL}/references/diagrams.md" in uris
    assert skill_md.startswith("---\nname: svg-authoring\n")
    # The installer's digest is defined over exactly this _manifest text.
    assert manifest == skill_install.manifest_json(skill_install.packaged_skill())


def test_skills_list_on_a_modern_session() -> None:
    async def scenario() -> list[str]:
        async with Client(mcp, extensions=[SkillsClientExtension()]) as client:
            return [str(s.uri) for s in await client.list_skills()]

    assert asyncio.run(scenario()) == [f"skill://{SKILL}/SKILL.md"]


def test_every_reference_the_skill_links_exists() -> None:
    skill = skill_install.packaged_skill()
    body = skill.files["SKILL.md"].decode()
    linked = set(re.findall(r"\]\((references/[a-z-]+\.md)\)", body))
    assert linked == {p for p in skill.files if p.startswith("references/")}


def test_instructions_are_a_short_preamble_pointing_at_the_skill() -> None:
    assert len(_INSTRUCTIONS) < 2000
    assert f"skill://{SKILL}/SKILL.md" in _INSTRUCTIONS
    assert f"skill://svg-mcp/{SKILL}/SKILL.md" in _INSTRUCTIONS  # behind mcp-combiner


def test_the_skill_names_only_css_style_keys() -> None:
    skill = skill_install.packaged_skill()
    text = "\n".join(content.decode() for content in skill.files.values())
    for snake in ("stroke_width", "font_size", "font_family", "text_anchor", "fill_opacity"):
        assert snake not in text, snake


# --- standalone installer --------------------------------------------------------


def _marker(directory: Path) -> dict[str, str]:
    data: dict[str, str] = json.loads((directory / ".installed-by").read_text())
    return data


def test_install_writes_the_skill_and_its_marker(homes: Path) -> None:
    roots: dict[skill_install.Target, Path] = {
        "claude": homes / "claude" / "skills",
        "agents": homes / ".agents" / "skills",
    }
    for target, root in roots.items():
        outcome = skill_install.install(target)
        assert outcome.action == "installed" and outcome.path == root / SKILL
        assert (root / SKILL / "SKILL.md").is_file()
        assert (root / SKILL / "references" / "charts.md").is_file()
        marker = _marker(root / SKILL)
        manifest = skill_install.manifest_json(skill_install.packaged_skill())
        assert marker["owner"] == "standalone" and marker["source"] == "svg-mcp"
        assert marker["skill"] == SKILL
        assert marker["digest"] == "sha256:" + hashlib.sha256(manifest.encode()).hexdigest()
        assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", marker["installed_at"])
        assert [p.name for p in root.iterdir()] == [SKILL]  # no staging left behind


def test_claude_target_falls_back_to_dot_claude(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    assert skill_install.target_dir("claude") == tmp_path / ".claude" / "skills"


def test_reinstall_is_a_no_op_when_current_and_updates_when_stale(homes: Path) -> None:
    skill_install.install("claude")
    assert skill_install.install("claude").action == "current"
    directory = homes / "claude" / "skills" / SKILL
    marker = _marker(directory)
    marker["digest"] = "sha256:" + "0" * 64
    (directory / ".installed-by").write_text(json.dumps(marker))
    (directory / "stray.md").write_text("old file")
    assert skill_install.install("claude").action == "updated"
    assert not (directory / "stray.md").exists()  # replaced wholesale, not merged


def test_a_combiner_owned_copy_is_left_alone(homes: Path) -> None:
    directory = homes / "claude" / "skills" / SKILL
    directory.mkdir(parents=True)
    marker = {"owner": "mcp-combiner", "source": "svg-mcp", "skill": SKILL}
    (directory / ".installed-by").write_text(json.dumps(marker))
    (directory / "SKILL.md").write_text("combiner copy")
    assert skill_install.install("claude").action == "combiner-managed"
    assert skill_install.uninstall("claude").action == "combiner-managed"
    assert (directory / "SKILL.md").read_text() == "combiner copy"
    assert "managed by mcp-combiner" in skill_install.status("claude")
    assert "leaves it alone" in skill_install.status("claude")


@pytest.mark.parametrize(
    "marker",
    [None, {"owner": "standalone", "source": "cribsheet", "skill": SKILL}],
    ids=["unmarked", "other-source"],
)
def test_unmarked_or_foreign_copies_are_skipped(homes: Path, marker: dict[str, str] | None) -> None:
    directory = homes / "claude" / "skills" / SKILL
    directory.mkdir(parents=True)
    (directory / "SKILL.md").write_text("someone else's")
    if marker is not None:
        (directory / ".installed-by").write_text(json.dumps(marker))
    install = skill_install.install("claude")
    remove = skill_install.uninstall("claude")
    assert install.action == remove.action == "skipped" and not install.ok
    assert (directory / "SKILL.md").read_text() == "someone else's"


def test_uninstall_removes_only_our_copy(homes: Path) -> None:
    assert skill_install.uninstall("agents").action == "absent"
    skill_install.install("agents")
    assert skill_install.uninstall("agents").action == "removed"
    assert not (homes / ".agents" / "skills" / SKILL).exists()


def test_cli(homes: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert skill_install.cli(["install"]) == 0
    assert skill_install.cli(["status", "--target", "agents"]) == 0
    out = capsys.readouterr().out
    assert "claude: installed" in out and "agents: installed" in out
    assert "agents: standalone copy" in out and "up to date" in out
    (homes / "claude" / "skills" / SKILL / ".installed-by").unlink()
    assert skill_install.cli(["install", "--target", "claude"]) == 1  # now unmarked: skipped


# --- review follow-ups (2026-11-29) ----------------------------------------------


def test_skill_name_meets_claude_codes_rule() -> None:
    # Claude Code drops an MCP skill whose name fails this, without saying so.
    skill = skill_install.packaged_skill()
    assert re.fullmatch(r"(?=.{1,64}$)[a-z0-9]+(?:-[a-z0-9]+)*", skill.name)
    assert 0 < len(skill.description) <= 1024


def test_the_guide_kept_what_the_old_instructions_said() -> None:
    """Parity guard for the split: phrases a model relies on must survive somewhere in the
    skill (SKILL.md or a reference)."""
    skill = skill_install.packaged_skill()
    text = "\n".join(content.decode() for content in skill.files.values())
    for phrase in (
        "create_session",
        "end_session",
        "document_id",
        "exactly as returned",
        "show me",
        "stateless",
        "import_svg",
        "boolean",
        "layout_diagram",
        "add_chart",
        "add_table",
        "load_theme",
        "measure_text",
        "export_render",
        "reflow",
    ):
        assert phrase in text, phrase


def test_symlinked_skill_dir_is_never_written_or_removed(homes: Path) -> None:
    real = homes / "elsewhere" / SKILL
    real.mkdir(parents=True)
    (real / "SKILL.md").write_text("mine")
    root = homes / "claude" / "skills"
    root.mkdir(parents=True)
    (root / SKILL).symlink_to(real)
    install = skill_install.install("claude")
    remove = skill_install.uninstall("claude")
    assert install.action == remove.action == "skipped"
    assert "symlink" in install.message
    assert (real / "SKILL.md").read_text() == "mine"


def test_symlinked_target_dir_is_followed(homes: Path) -> None:
    real = homes / "real-skills"
    real.mkdir()
    (homes / "claude").mkdir()
    (homes / "claude" / "skills").symlink_to(real)
    assert skill_install.install("claude").action == "installed"
    assert (real / SKILL / "SKILL.md").is_file()


def test_unwritable_target_is_reported_not_raised(homes: Path) -> None:
    root = homes / "claude" / "skills"
    root.mkdir(parents=True)
    root.chmod(0o500)
    try:
        outcome = skill_install.install("claude")
    finally:
        root.chmod(0o700)
    assert outcome.action == "skipped" and "couldn't write" in outcome.message


def test_skip_warnings_go_to_stderr(homes: Path, capsys: pytest.CaptureFixture[str]) -> None:
    directory = homes / "claude" / "skills" / SKILL
    directory.mkdir(parents=True)
    assert skill_install.cli(["install", "--target", "claude"]) == 1
    captured = capsys.readouterr()
    assert "not touching it" in captured.err and captured.out == ""


def _run_svg_mcp(argv: list[str], home: Path) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "HOME": str(home), "CLAUDE_CONFIG_DIR": str(home / "claude")}
    return subprocess.run(
        [sys.executable, "-c", "from svg_mcp.server import main; main()", *argv],
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
        check=False,
    )


def test_main_dispatches_skills_after_other_options(tmp_path: Path) -> None:
    done = _run_svg_mcp(["--transport", "http", "skills", "status", "--target", "agents"], tmp_path)
    assert done.returncode == 0 and "agents: not installed" in done.stdout
    bogus = _run_svg_mcp(["--bogus"], tmp_path)
    assert bogus.returncode == 2 and "unrecognized arguments: --bogus" in bogus.stderr


def test_version_line_is_what_the_launchers_parse(tmp_path: Path) -> None:
    from svg_mcp import __version__

    done = _run_svg_mcp(["--version"], tmp_path)
    assert done.returncode == 0
    assert done.stdout.strip() == f"svg-mcp {__version__}"
    assert done.stdout.split()[-1] == __version__  # awk '{print $NF}'


PLUGIN = Path(__file__).resolve().parents[1] / "plugins" / "claude"
LAUNCHER = PLUGIN / "bin" / "svg-mcp"
PIN = json.loads((PLUGIN / ".claude-plugin" / "plugin.json").read_text())["version"]

# uvx that serves everything, logging what it was asked to run.
UVX_OK = 'echo "uvx $*"'
# uvx whose pinned spec's --version probe fails (a failed PyPI publish).
UVX_NO_PIN = 'case "$1" in svg-mcp@*) [ "$2" = --version ] && exit 1 ;; esac\necho "uvx $*"'


def _stub(bin_dir: Path, name: str, script: str) -> None:
    path = bin_dir / name
    path.write_text(f"#!/bin/sh\n{script}\n")
    path.chmod(0o755)


def _launch(
    tmp_path: Path,
    args: list[str],
    *,
    svg_mcp: str | None = None,
    uvx: str | None = UVX_OK,
    extra_env: dict[str, str] | None = None,
    path_prefix: list[Path] | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run bin/svg-mcp with stand-in svg-mcp / uvx binaries and a clean PATH."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    if svg_mcp is not None:
        _stub(bin_dir, "svg-mcp", svg_mcp)
    if uvx is not None:
        _stub(bin_dir, "uvx", uvx)
    dirs = [*(path_prefix or []), bin_dir]
    env = {
        "PATH": ":".join([*map(str, dirs), "/usr/bin", "/bin"]),
        "HOME": str(tmp_path),
        **(extra_env or {}),
    }
    return subprocess.run(
        ["bash", str(LAUNCHER), *args],
        capture_output=True,
        text=True,
        env=env,
        timeout=30,
        check=False,
    )


needs_bash = pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")


@needs_bash
@pytest.mark.parametrize(
    ("svg_mcp", "uvx", "expected"),
    [
        (None, UVX_OK, "uvx svg-mcp@{v} skills status"),
        ("exit 1", UVX_OK, "uvx svg-mcp@{v} skills status"),
        ("echo 'svg-mcp 0.0.1'", UVX_OK, "uvx svg-mcp@{v} skills status"),
        ("echo 'not a version'", UVX_OK, "uvx svg-mcp@{v} skills status"),
        (
            'echo "svg-mcp {v}"; if [ "$1" = skills ]; then echo "path $*"; fi',
            UVX_OK,
            "path skills status",
        ),
        (
            'echo "svg-mcp 99.0.0"; if [ "$1" = skills ]; then echo "path $*"; fi',
            None,
            "path skills status",
        ),
        (None, UVX_NO_PIN, "uvx svg-mcp skills status"),
    ],
    ids=[
        "nothing-installed",
        "broken-path-binary",
        "too-old",
        "non-version-output",
        "equal-to-pin",
        "newer-needs-no-uvx",
        "pin-unfetchable",
    ],
)
def test_launcher_route(
    tmp_path: Path, svg_mcp: str | None, uvx: str | None, expected: str
) -> None:
    done = _launch(
        tmp_path, ["skills", "status"], svg_mcp=svg_mcp and svg_mcp.replace("{v}", PIN), uvx=uvx
    )
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip().splitlines()[-1] == expected.format(v=PIN)


@needs_bash
def test_launcher_says_when_it_falls_back_to_the_latest(tmp_path: Path) -> None:
    done = _launch(tmp_path, ["--version"], uvx=UVX_NO_PIN)
    assert f"svg-mcp@{PIN} could not be fetched; trying the latest release" in done.stderr


@needs_bash
def test_an_explicit_version_is_used_as_given(tmp_path: Path) -> None:
    """SVG_MCP_VERSION means exactly that release: no installed binary, no fallback."""
    done = _launch(
        tmp_path,
        ["skills", "status"],
        svg_mcp='echo "svg-mcp 99.0.0"',
        uvx=UVX_NO_PIN,
        extra_env={"SVG_MCP_VERSION": "0.11.2"},
    )
    assert done.stdout.strip() == "uvx svg-mcp@0.11.2 skills status"


@needs_bash
def test_a_checkout_wins(tmp_path: Path) -> None:
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    (checkout / "pyproject.toml").write_text("")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    _stub(bin_dir, "uv", 'echo "uv $*"')
    done = _launch(tmp_path, ["--version"], extra_env={"SVG_MCP_DEV": str(checkout)})
    assert done.stdout.strip() == f"uv run --project {checkout} svg-mcp --version"


@needs_bash
def test_the_launcher_skips_itself_on_path(tmp_path: Path) -> None:
    """The launcher is named svg-mcp too. With its own directory first on PATH it must look
    past itself to the real svg-mcp, not loop or give up on an installed one."""
    done = _launch(
        tmp_path,
        ["skills", "status"],
        svg_mcp='echo "svg-mcp 99.0.0"; if [ "$1" = skills ]; then echo "path $*"; fi',
        path_prefix=[LAUNCHER.parent],
    )
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip().splitlines()[-1] == "path skills status"


@needs_bash
@pytest.mark.parametrize("route", ["path", "pinned"])
def test_piped_input_reaches_svg_mcp(tmp_path: Path, route: str) -> None:
    """Input piped into the launcher reaches the svg-mcp it runs, on every route. The PATH
    walk once read its list on stdin, which the exec'd binary then inherited."""
    reader = 'if [ "$1" = --version ]; then echo "svg-mcp 99.0.0"; exit 0; fi; echo "got: $(cat)"'
    uvx = 'if [ "$2" = --version ]; then exit 0; fi; echo "got: $(cat)"'
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    _stub(bin_dir, "uvx", uvx)
    if route == "path":
        _stub(bin_dir, "svg-mcp", reader)
    done = subprocess.run(
        ["bash", str(LAUNCHER), "import"],
        input="the body\n",
        capture_output=True,
        text=True,
        env={"PATH": f"{bin_dir}:/usr/bin:/bin", "HOME": str(tmp_path)},
        timeout=30,
        check=False,
    )
    assert done.stdout.strip() == "got: the body", done.stderr


@needs_bash
def test_a_hung_installed_svg_mcp_counts_as_unusable(tmp_path: Path) -> None:
    """--version is bounded at 5 s (macOS has no timeout(1)): a hung install falls through
    to the pin instead of hanging the launcher, and /svg-mcp:skill with it."""
    import time

    start = time.monotonic()
    done = _launch(tmp_path, ["skills", "status"], svg_mcp="exec sleep 60")
    assert time.monotonic() - start < 20
    assert done.stdout.strip().splitlines()[-1] == f"uvx svg-mcp@{PIN} skills status"


@needs_bash
def test_an_explicit_version_without_uvx_runs_nothing(tmp_path: Path) -> None:
    """SVG_MCP_VERSION is never second-guessed: without uvx it can't be fetched, so neither
    an installed svg-mcp of another version nor anything else runs."""
    env = {"SVG_MCP_VERSION": "0.11.2"}
    done = _launch(
        tmp_path, ["skills", "status"], svg_mcp='echo "svg-mcp 99.0.0"', uvx=None, extra_env=env
    )
    assert done.returncode == 127 and "needs uvx" in done.stderr
    probe = _launch(
        tmp_path,
        ["--version"],
        svg_mcp='echo "svg-mcp 99.0.0"',
        uvx=None,
        extra_env={**env, "SVG_MCP_LAUNCHER_PROBE": "1"},
    )
    assert probe.stdout.strip() == "none"


@needs_bash
@pytest.mark.parametrize(
    ("svg_mcp", "uvx", "env", "route"),
    [
        (None, UVX_OK, {}, "pinned"),
        (None, UVX_NO_PIN, {}, "latest"),
        ('echo "svg-mcp 99.0.0"', None, {}, "path"),
        (None, None, {}, "none"),
        (None, UVX_OK, {"SVG_MCP_VERSION": "0.11.2"}, "version"),
    ],
    ids=["pinned", "latest", "path", "none", "version"],
)
def test_probe_mode_names_the_route(
    tmp_path: Path, svg_mcp: str | None, uvx: str | None, env: dict[str, str], route: str
) -> None:
    """The hook asks SVG_MCP_LAUNCHER_PROBE=1 which route the launcher would take, so it can
    warn about a fallback (or a missing uvx) without duplicating the rules."""
    done = _launch(
        tmp_path,
        ["--transport", "streamable-http"],
        svg_mcp=svg_mcp,
        uvx=uvx,
        extra_env={"SVG_MCP_LAUNCHER_PROBE": "1", **env},
    )
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == route


@needs_bash
@pytest.mark.parametrize(
    ("typed", "expected"),
    [
        ("", "install --target claude"),
        ("status", "status --target claude"),
        ("--target agents", "install --target agents"),
        ("status --target agents", "status --target agents"),
        ("uninstall --target all", "uninstall --target all"),
    ],
)
def test_claude_skill_command(tmp_path: Path, typed: str, expected: str) -> None:
    """/svg-mcp:skill puts its default target FIRST, so a typed --target (later) wins, and
    the CLI's empty action means install. Runs the command file's own line."""
    command = (PLUGIN / "commands" / "skill.md").read_text()
    line = '!`"${CLAUDE_PLUGIN_ROOT}/bin/svg-mcp" skills --target claude $ARGUMENTS`'
    assert line in command
    assert "${ARGUMENTS" not in command  # Claude Code substitutes $ARGUMENTS only
    argv = ["skills", "--target", "claude", *typed.split()]
    real = Path(sys.executable).parent / "svg-mcp"  # this venv's own CLI
    stub = f'[ "$1" = --version ] && echo "svg-mcp {PIN}" && exit 0; exec "{real}" "$@"'
    done = _launch(
        tmp_path,
        argv,
        svg_mcp=stub,
        extra_env={"CLAUDE_CONFIG_DIR": str(tmp_path / "claude")},
    )
    assert done.returncode == 0, done.stderr
    action, _, target = expected.partition(" --target ")
    targets = ["claude", "agents"] if target == "all" else [target]
    for line_out, want in zip(done.stdout.strip().splitlines(), targets, strict=True):
        assert line_out.startswith(f"{want}:"), done.stdout
    if action == "install":
        assert "installed" in done.stdout
    if action == "status":
        assert "not installed" in done.stdout


def test_a_failed_swap_never_destroys_the_previous_copy(
    homes: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Both the swap and the restore fail (e.g. a concurrent installer): the previous copy
    must survive in the staging folder, and the message must say where."""
    skill_install.install("claude")
    directory = homes / "claude" / "skills" / SKILL
    (directory / "user-note.md").write_text("keep me")
    marker = _marker(directory)
    marker["digest"] = "sha256:" + "0" * 64  # force an update
    (directory / ".installed-by").write_text(json.dumps(marker))

    real_rename = Path.rename

    def failing_rename(self: Path, target: Path | str) -> Path:
        if Path(target) == directory:
            raise OSError(39, "Directory not empty")
        return real_rename(self, target)

    monkeypatch.setattr(Path, "rename", failing_rename)
    outcome = skill_install.install("claude")
    monkeypatch.setattr(Path, "rename", real_rename)

    assert outcome.action == "skipped" and "kept at" in outcome.message
    kept = Path(outcome.message.split("kept at ")[1].split(":")[0])
    assert (kept / "user-note.md").read_text() == "keep me"


def test_a_failed_swap_with_a_successful_restore_leaves_it_unchanged(
    homes: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    skill_install.install("claude")
    directory = homes / "claude" / "skills" / SKILL
    marker = _marker(directory)
    marker["digest"] = "sha256:" + "0" * 64
    (directory / ".installed-by").write_text(json.dumps(marker))
    real_rename = Path.rename

    def fail_new_only(self: Path, target: Path | str) -> Path:
        if self.name == "new" and Path(target) == directory:
            raise OSError(39, "Directory not empty")
        return real_rename(self, target)

    monkeypatch.setattr(Path, "rename", fail_new_only)
    outcome = skill_install.install("claude")
    monkeypatch.setattr(Path, "rename", real_rename)
    assert outcome.action == "skipped" and "left unchanged" in outcome.message
    assert (directory / "SKILL.md").is_file()
    assert [p.name for p in directory.parent.iterdir()] == [SKILL]  # staging cleaned up


def test_marker_source_is_the_servers_own_name() -> None:
    """mcp-combiner treats a standalone copy as the same source when the marker's `source`
    equals the server's serverInfo.name (or its config key), so the two must not drift."""
    server_name, source = mcp.name, skill_install.SOURCE
    assert source == server_name


def test_cli_action_defaults_to_install(homes: Path) -> None:
    assert skill_install.cli(["--target", "agents"]) == 0
    assert (homes / ".agents" / "skills" / SKILL / "SKILL.md").is_file()


DIRECTIVE = Path(__file__).resolve().parents[1] / "DIRECTIVE.md"


def test_the_directive_keeps_its_cues_always_on() -> None:
    """The always-on directive must keep the cues that have to fire BEFORE the skill loads
    (a skill only loads once the model already thinks of svg-mcp), so a later trim can't
    quietly move them into the skill. Light by design: under a hard size cap."""
    text = DIRECTIVE.read_text()
    assert len(text) <= 3000, len(text)
    for phrase in (
        "About to write `<svg`",  # cue 1
        "create_document",
        "import_svg",
        "render_document",
        "About to place boxes, arrows, bars or rows by coordinate",  # cue 2
        "add_diagram_node",
        "layout_diagram",
        "add_chart",
        "add_table",
        "More than a couple of calls ahead",  # cue 3
        "start_preview",
        "create_session",  # the contract every call depends on
        "document_id",
        "svg-authoring",  # where the detail lives
        "skill://svg-authoring/SKILL.md",
    ):
        assert phrase in text, phrase
    assert text.count("**Catch yourself:**") == 3  # one per cue


def test_the_server_reports_its_own_version() -> None:
    """serverInfo.version (and the startup banner) is svg-mcp's version, not fastmcp's."""
    assert mcp.version == __version__
