"""Rich rendering to stderr: tables, warnings, progress displays."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Iterable

from rich.console import Console
from rich.markup import escape
from rich.table import Table

if TYPE_CHECKING:
    from maven_client.download import DownloadResult
    from maven_client.identify import IdentifyResult

err_console = Console(stderr=True, highlight=False)


def warn(message: str) -> None:
    err_console.print(f"[yellow]warning:[/yellow] {escape(message)}")


def error(message: str) -> None:
    err_console.print(f"[red]error:[/red] {escape(message)}")


def _millis(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def format_timestamp(value: Any) -> str:
    millis = _millis(value)
    if millis is None:
        return ""
    return datetime.fromtimestamp(millis / 1000, UTC).strftime("%Y-%m-%d")


def newest_first(docs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Sort docs by their ``timestamp`` (most recent first).

    Docs without a usable timestamp keep their original relative order and go last.
    The sort is stable, so docs with equal timestamps keep the server's order.
    """
    dated = [d for d in docs if _millis(d.get("timestamp")) is not None]
    undated = [d for d in docs if _millis(d.get("timestamp")) is None]
    dated.sort(key=lambda d: _millis(d["timestamp"]), reverse=True)
    return dated + undated


def format_size(size: int | None) -> str:
    if size is None:
        return ""
    value = float(size)
    for unit in ("B", "KiB", "MiB", "GiB"):
        if value < 1024 or unit == "GiB":
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return str(size)


def _text(value: Any) -> str:
    return "" if value is None else escape(str(value))


def search_table(docs: list[dict[str, Any]], num_found: int) -> Table:
    table = Table(caption=f"showing {len(docs)} of {num_found} results", caption_justify="right")
    table.add_column("groupId", style="cyan", overflow="fold")
    table.add_column("artifactId", style="green", overflow="fold")
    table.add_column("version", overflow="fold")
    table.add_column("packaging")
    table.add_column("updated")
    for doc in newest_first(docs):
        table.add_row(
            _text(doc.get("g")),
            _text(doc.get("a")),
            _text(doc.get("v") or doc.get("latestVersion")),
            _text(doc.get("p")),
            format_timestamp(doc.get("timestamp")),
        )
    return table


_STATUS_STYLE = {
    "downloaded": "green",
    "identified": "green",
    "skipped": "yellow",
    "not_found": "yellow",
    "failed": "red",
    "error": "red",
}


def _status(status: str) -> str:
    style = _STATUS_STYLE.get(status, "")
    return f"[{style}]{escape(status)}[/{style}]" if style else escape(status)


def download_table(results: Iterable[DownloadResult]) -> Table:
    table = Table()
    table.add_column("file", style="cyan", overflow="fold")
    table.add_column("size", justify="right")
    table.add_column("checksum")
    table.add_column("status")
    table.add_column("message", overflow="fold")
    for r in results:
        table.add_row(
            _text(r.name),
            format_size(r.size),
            _text(r.checksum or ""),
            _status(r.status),
            _text(r.message or ""),
        )
    return table


def identify_table(results: Iterable[IdentifyResult]) -> Table:
    table = Table()
    table.add_column("jar", style="cyan", overflow="fold")
    table.add_column("coordinates", style="green", overflow="fold")
    table.add_column("method")
    table.add_column("status")
    table.add_column("message", overflow="fold")
    for r in results:
        table.add_row(
            _text(r.path),
            _text(r.coordinates or ""),
            _text(r.method or ""),
            _status(r.status),
            _text(r.message or ""),
        )
    return table
