"""Console formatting (Rich tables) and raw output helpers."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timezone
from pathlib import Path
import re
import sys
from typing import Any

from rich.console import Console
from rich.table import Table

from maven_client.api import SearchResult
from maven_client.identify import IdentifyResult

_PRERELEASE_RANKS: dict[str, int] = {
    "snapshot": 0,
    "alpha": 1,
    "a": 1,
    "beta": 2,
    "b": 2,
    "milestone": 3,
    "m": 3,
    "rc": 4,
    "cr": 4,
}
_VERSION_TOKEN_RE = re.compile(r"\d+|[a-zA-Z]+")


def _timestamp_sort_value(doc: dict[str, Any]) -> int:
    raw = doc.get("timestamp")
    if raw is None:
        return -1
    try:
        return int(raw)
    except (TypeError, ValueError):
        return -1


def _version_sort_key(version: str) -> tuple[tuple[int, ...], int, tuple[tuple[int, int, str], ...], str]:
    """Return a comparable sort key for Maven-style version strings."""
    tokens = _VERSION_TOKEN_RE.findall(version)
    numeric_prefix: list[int] = []
    idx = 0
    while idx < len(tokens) and tokens[idx].isdigit():
        numeric_prefix.append(int(tokens[idx]))
        idx += 1

    rest = tokens[idx:]
    if not rest:
        release_rank = 6  # Final release sorts above prereleases
    else:
        first_qual = rest[0].lower()
        release_rank = _PRERELEASE_RANKS.get(first_qual, 5)

    qual_tokens: list[tuple[int, int, str]] = []
    for tok in rest:
        if tok.isdigit():
            qual_tokens.append((1, int(tok), ""))
        else:
            qual_tokens.append((0, 0, tok.lower()))

    return (tuple(numeric_prefix), release_rank, tuple(qual_tokens), version)


def sort_search_docs(
    docs: Sequence[dict[str, Any]],
    *,
    sort_by: str = "auto",
    is_gav_result: bool = False,
) -> list[dict[str, Any]]:
    """Sort search docs for table display according to `sort_by`."""
    effective = ("updated" if is_gav_result else "none") if sort_by == "auto" else sort_by
    if effective == "none":
        return list(docs)
    if effective == "updated":
        return sorted(
            docs,
            key=lambda d: (
                _timestamp_sort_value(d),
                _version_sort_key(str(d.get("v") or d.get("latestVersion") or "")),
            ),
            reverse=True,
        )
    if effective == "version":
        return sorted(
            docs,
            key=lambda d: (
                _version_sort_key(str(d.get("v") or d.get("latestVersion") or "")),
                _timestamp_sort_value(d),
            ),
            reverse=True,
        )
    raise ValueError(f"Unsupported sort mode: {sort_by!r}")


def format_timestamp_ms(timestamp_ms: Any) -> str:
    """Format a millisecond epoch timestamp as YYYY-MM-DD (UTC)."""
    if timestamp_ms is None:
        return ""
    try:
        seconds = int(timestamp_ms) / 1000.0
        return datetime.fromtimestamp(seconds, tz=timezone.utc).strftime("%Y-%m-%d")
    except (TypeError, ValueError, OSError, OverflowError):
        return ""


def render_search_table(
    result: SearchResult,
    *,
    console: Console,
    sort_by: str = "auto",
) -> None:
    """Render Maven Central search results as a Rich table to the given console."""
    docs = result.docs
    if docs:
        first_idx = result.start + 1
        last_idx = result.start + len(docs)
        title = (
            f"Maven Central Search Results "
            f"(showing {first_idx}–{last_idx} of {result.num_found})"
        )
    else:
        title = f"Maven Central Search Results (0 of {result.num_found})"

    is_gav_result = any(bool(doc.get("v")) for doc in docs)
    sorted_docs = sort_search_docs(docs, sort_by=sort_by, is_gav_result=is_gav_result)
    has_version_count = (
        not is_gav_result
        and any(doc.get("versionCount") not in (None, "", 0) for doc in sorted_docs)
    )

    table = Table(title=title, show_lines=False)
    table.add_column("Group", style="cyan", overflow="fold")
    table.add_column("Artifact", style="bold green", overflow="fold")
    table.add_column("Version" if is_gav_result else "Latest Version", style="yellow")
    table.add_column("Packaging", style="magenta")
    if has_version_count:
        table.add_column("Versions", justify="right")
    table.add_column("Updated", style="dim")

    for doc in sorted_docs:
        group = str(doc.get("g", ""))
        artifact = str(doc.get("a", ""))
        version = str(doc.get("v") or doc.get("latestVersion") or "")
        packaging = str(doc.get("p", ""))
        updated = format_timestamp_ms(doc.get("timestamp"))
        if has_version_count:
            version_count = str(doc.get("versionCount", ""))
            table.add_row(group, artifact, version, packaging, version_count, updated)
        else:
            table.add_row(group, artifact, version, packaging, updated)

    console.print(table)


def render_identify_table(
    results: Sequence[IdentifyResult],
    *,
    console: Console,
) -> None:
    """Render JAR identification results as a Rich table to the given console."""
    table = Table(title="JAR Identification Results", show_lines=False)
    table.add_column("File", style="bold", overflow="fold")
    table.add_column("Group", style="cyan", overflow="fold")
    table.add_column("Artifact", style="green", overflow="fold")
    table.add_column("Version", style="yellow")
    table.add_column("Method", style="magenta")
    table.add_column("SHA-1", style="dim", no_wrap=True)

    for res in results:
        if res.found and res.gav is not None:
            group = res.gav.group_id
            artifact = res.gav.artifact_id
            version = res.gav.version
            method = res.method or ""
        else:
            group = "—"
            artifact = "—"
            version = "—"
            method = "[red]not found[/red]"

        table.add_row(
            str(res.file),
            group,
            artifact,
            version,
            method,
            res.sha1[:12],
        )

    console.print(table)


def write_output(content: str, output: str | None) -> None:
    """Write content to stdout ('-'), a file path, or skip if output is None."""
    if output is None:
        return
    if output == "-":
        sys.stdout.write(content)
        if content and not content.endswith("\n"):
            sys.stdout.write("\n")
        sys.stdout.flush()
    else:
        path = Path(output)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
