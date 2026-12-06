"""Filesystem confinement for tool arguments that name paths.

The server is long-lived and may be shared, so a tool argument such as ``import_svg(path=...)``
or ``export_render(path=...)`` must not read or write outside the directories the operator
listed in ``SVG_MCP_READ_DIRS`` / ``SVG_MCP_WRITE_DIRS`` (or the config file's ``read_dirs`` /
``write_dirs``). When no directory is configured, file paths are disabled and only inline
content is accepted — the safe default for a network service.
"""

from __future__ import annotations

import os
from pathlib import Path

from .model.errors import InvalidArgument

PathRoots = tuple[str, ...]


def _roots(entries: PathRoots) -> tuple[Path, ...]:
    return tuple(Path(entry).expanduser().resolve() for entry in entries)


def _check(path: str, roots: PathRoots, kind: str) -> Path:
    if not roots:
        raise InvalidArgument(
            f"file {kind} paths are disabled on this server (no {kind} directories configured); "
            f"pass the content inline instead, or ask the operator to set "
            f"SVG_MCP_{kind.upper()}_DIRS"
        )
    candidate = Path(path)
    if not candidate.is_absolute():
        raise InvalidArgument(f"provide an absolute path (got {path!r})")
    resolved = candidate.resolve()
    for root in _roots(roots):
        if resolved == root or root in resolved.parents:
            return resolved
    allowed = ", ".join(str(root) for root in _roots(roots))
    raise InvalidArgument(
        f"path {str(resolved)!r} is outside the allowed {kind} directories: {allowed}"
    )


def resolve_read(path: str, roots: PathRoots) -> Path:
    """Resolve a path the caller wants to read, rejecting anything outside ``roots``."""
    return _check(path, roots, "read")


def resolve_write(path: str, roots: PathRoots) -> Path:
    """Resolve a path the caller wants to write, rejecting anything outside ``roots``."""
    return _check(path, roots, "write")


def split_dirs(value: str | None) -> list[str]:
    """Accept either a JSON-ish list (``["/a","/b"]``) or an ``os.pathsep``-separated string."""
    if value is None or value.strip() == "":
        return []
    text = value.strip()
    if text.startswith("["):
        import json

        try:
            parsed = json.loads(text)
        except json.JSONDecodeError as exc:  # pragma: no cover - config error path
            raise ValueError(f"expected a JSON list of paths: {exc}") from exc
        if not isinstance(parsed, list) or not all(isinstance(item, str) for item in parsed):
            raise ValueError("expected a JSON list of path strings")
        return parsed
    return [entry for entry in text.split(os.pathsep) if entry]
