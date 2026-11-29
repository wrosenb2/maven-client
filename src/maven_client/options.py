"""Click options shared between commands, and tty-dependent default resolution."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Callable

import click

from maven_client.http import DEFAULT_TIMEOUT

DEFAULT_SEARCH_URL = "https://central.sonatype.com/"
DEFAULT_REPO_URL = "https://repo1.maven.org/maven2/"


def _isatty(stream) -> bool:
    try:
        return stream.isatty()
    except (AttributeError, ValueError):
        return False


def timeout_option(f: Callable) -> Callable:
    return click.option(
        "--timeout",
        type=click.FloatRange(min=0, min_open=True),
        default=DEFAULT_TIMEOUT,
        show_default=True,
        help="Per-request timeout in seconds.",
    )(f)


def output_options(f: Callable) -> Callable:
    f = click.option(
        "--no-output",
        is_flag=True,
        help="Do not write the response output anywhere.",
    )(f)
    f = click.option(
        "-o",
        "--output",
        metavar="PATH",
        default=None,
        help="Write the response output to PATH ('-' for stdout). "
        "[default: stdout if it is not a terminal, otherwise nothing]",
    )(f)
    return f


def pretty_option(f: Callable) -> Callable:
    return click.option(
        "-p",
        "--pretty/--no-pretty",
        default=None,
        help="Show a table on stderr. [default: true if stderr is a terminal]",
    )(f)


def progress_option(f: Callable) -> Callable:
    return click.option(
        "--progress/--no-progress",
        default=None,
        help="Show progress on stderr. [default: true if stderr is a terminal]",
    )(f)


def resolve_output(output: str | None, no_output: bool) -> str | None:
    if no_output and output is not None:
        raise click.UsageError("--output and --no-output are mutually exclusive")
    if no_output:
        return None
    if output is None:
        return None if _isatty(sys.stdout) else "-"
    return output


def resolve_pretty(pretty: bool | None) -> bool:
    return _isatty(sys.stderr) if pretty is None else pretty


def resolve_progress(progress: bool | None) -> bool:
    return _isatty(sys.stderr) if progress is None else progress


def write_output(target: str | None, data: bytes) -> None:
    if target is None:
        return
    if target == "-":
        if not data.endswith(b"\n"):
            data += b"\n"
        sys.stdout.flush()
        stream = getattr(sys.stdout, "buffer", None)
        if stream is not None:
            stream.write(data)
            stream.flush()
        else:
            sys.stdout.write(data.decode("utf-8", errors="replace"))
            sys.stdout.flush()
        return
    Path(target).write_bytes(data)
