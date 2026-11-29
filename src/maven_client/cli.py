"""Click CLI entry point for maven-client."""

from __future__ import annotations

import json
from pathlib import Path
import sys

import click
from rich.console import Console
from rich.progress import (
    BarColumn,
    MofNCompleteColumn,
    Progress,
    SpinnerColumn,
    TextColumn,
    TimeElapsedColumn,
)

from maven_client import __version__
from maven_client.api import DEFAULT_BASE_URL, MavenClient, MavenClientError
from maven_client.coordinates import GAV, join_query_parts, should_default_core_gav
from maven_client.download import download_artifacts
from maven_client.formatting import (
    render_identify_table,
    render_search_table,
    write_output,
)
from maven_client.identify import IdentifyResult, identify_jar


def _is_stdout_tty() -> bool:
    return bool(getattr(sys.stdout, "isatty", lambda: False)())


def _is_stderr_tty() -> bool:
    return bool(getattr(sys.stderr, "isatty", lambda: False)())


def _resolve_output_target(output: str | None, no_output: bool) -> str | None:
    if no_output and output is not None:
        raise click.UsageError("Cannot specify both --output and --no-output.")
    if no_output:
        return None
    if output is not None:
        return output
    return None if _is_stdout_tty() else "-"


class OptionalBoolFlagCommand(click.Command):
    """Click Command supporting '--flag=<bool>' in addition to '--flag' and '--no-flag'."""

    optional_bool_flags: dict[str, tuple[str, str]] = {
        "--pretty": ("--pretty", "--no-pretty"),
        "-p": ("--pretty", "--no-pretty"),
        "--progress": ("--progress", "--no-progress"),
        "--verify": ("--verify", "--no-verify"),
    }

    def parse_args(self, ctx: click.Context, args: list[str]) -> list[str]:
        rewritten: list[str] = []
        stop_options = False
        for arg in args:
            if stop_options:
                rewritten.append(arg)
                continue
            if arg == "--":
                stop_options = True
                rewritten.append(arg)
                continue
            if "=" in arg:
                opt_name, raw_val = arg.split("=", 1)
                pair = self.optional_bool_flags.get(opt_name)
                if pair is not None:
                    try:
                        parsed = click.BOOL.convert(raw_val, None, ctx)
                    except click.BadParameter as exc:
                        raise click.BadParameter(
                            f"{raw_val!r} is not a valid boolean.",
                            ctx=ctx,
                            param_hint=opt_name,
                        ) from exc
                    rewritten.append(pair[0] if parsed else pair[1])
                    continue
            rewritten.append(arg)
        return super().parse_args(ctx, rewritten)


@click.group(context_settings={"help_option_names": ["-h", "--help"]})
@click.version_option(version=__version__)
def cli() -> None:
    """Search, download, and identify Java packages on Maven Central."""


@cli.command(cls=OptionalBoolFlagCommand)
@click.option(
    "-u",
    "--url",
    default=DEFAULT_BASE_URL,
    show_default=True,
    help="Maven Central API base URL.",
)
@click.option(
    "-q",
    "--query",
    "query_parts",
    multiple=True,
    help="Query component (may be specified multiple times; joined with ' AND ').",
)
@click.option(
    "--wt",
    type=click.Choice(["json", "xml"], case_sensitive=False),
    default="json",
    show_default=True,
    help="Response format ('json' or 'xml').",
)
@click.option(
    "--core",
    default=None,
    help=(
        "Solr 'core' parameter (e.g. 'gav' or empty). Defaults to 'gav' when the "
        "query includes group and artifact without version, otherwise empty."
    ),
)
@click.option(
    "-n",
    "--limit",
    type=click.IntRange(min=0),
    default=20,
    show_default=True,
    help="Maximum number of results to return ('rows' parameter).",
)
@click.option(
    "-m",
    "--offset",
    type=click.IntRange(min=0),
    default=0,
    show_default=True,
    help="Result offset ('start' parameter).",
)
@click.option(
    "--all-pages",
    is_flag=True,
    default=False,
    help="Continue fetching pages until all matching results are exhausted.",
)
@click.option(
    "--progress/--no-progress",
    default=None,
    help=(
        "Show progress indicator on stderr when fetching all pages. "
        "Defaults to true if stderr is a tty."
    ),
)
@click.option(
    "-o",
    "--output",
    default=None,
    help=(
        "Where to write raw API output ('-' for stdout, or a file path). "
        "Defaults to none if stdout is a tty, otherwise '-'."
    ),
)
@click.option(
    "--no-output",
    is_flag=True,
    default=False,
    help="Disable writing raw API output.",
)
@click.option(
    "-p",
    "--pretty/--no-pretty",
    default=None,
    help=(
        "Display results in a pretty table on stderr (also accepts --pretty=true/false). "
        "Defaults to true if stderr is a tty."
    ),
)
@click.option(
    "--sort",
    "sort_by",
    type=click.Choice(["auto", "updated", "version", "none"], case_sensitive=False),
    default="auto",
    show_default=True,
    help=(
        "Table sort order: 'auto' puts most recent versions first for GAV results "
        "(preserving API order otherwise), 'updated' sorts newest timestamp first, "
        "'version' sorts highest version first, 'none' preserves API order."
    ),
)
@click.argument("query", required=False, default=None)
def search(
    url: str,
    query_parts: tuple[str, ...],
    wt: str,
    core: str | None,
    limit: int,
    offset: int,
    all_pages: bool,
    progress: bool | None,
    output: str | None,
    no_output: bool,
    pretty: bool | None,
    sort_by: str,
    query: str | None,
) -> None:
    """Search Maven Central packages by coordinates or metadata."""
    all_parts = list(query_parts)
    if query is not None:
        all_parts.append(query)

    try:
        combined_query = join_query_parts(all_parts)
    except ValueError as exc:
        raise click.UsageError(str(exc)) from exc

    if all_pages and limit == 0:
        raise click.UsageError("--limit must be greater than 0 when using --all-pages.")

    effective_output = _resolve_output_target(output, no_output)
    effective_pretty = _is_stderr_tty() if pretty is None else pretty
    effective_progress = _is_stderr_tty() if progress is None else progress
    effective_core = (
        ("gav" if should_default_core_gav(combined_query) else "")
        if core is None
        else core
    )
    err_console = Console(stderr=True)

    try:
        with MavenClient(base_url=url) as client:
            if all_pages:
                if effective_progress:
                    with Progress(
                        SpinnerColumn(),
                        TextColumn("[bold blue]{task.description}"),
                        BarColumn(),
                        MofNCompleteColumn(),
                        TimeElapsedColumn(),
                        console=err_console,
                        transient=False,
                    ) as prog:
                        task_id = prog.add_task("Fetching search results", total=None)

                        def on_page(fetched: int, total: int, page_num: int) -> None:
                            prog.update(
                                task_id,
                                description=f"Fetching search results (page {page_num})",
                                completed=fetched,
                                total=total,
                            )

                        result = client.search_all_pages(
                            combined_query,
                            wt=wt.lower(),
                            core=effective_core or None,
                            rows=limit,
                            start=offset,
                            on_page=on_page,
                        )
                        prog.update(
                            task_id,
                            completed=len(result.docs),
                            total=len(result.docs),
                        )
                else:
                    result = client.search_all_pages(
                        combined_query,
                        wt=wt.lower(),
                        core=effective_core or None,
                        rows=limit,
                        start=offset,
                    )
            else:
                result = client.search(
                    combined_query,
                    wt=wt.lower(),
                    core=effective_core or None,
                    rows=limit,
                    start=offset,
                )
    except MavenClientError as exc:
        raise click.ClickException(str(exc)) from exc

    if effective_pretty:
        render_search_table(result, console=err_console, sort_by=sort_by.lower())

    write_output(result.raw_text, effective_output)


@cli.command(cls=OptionalBoolFlagCommand)
@click.option(
    "-u",
    "--url",
    "download_url",
    default=None,
    help=(
        "Base URL to download artifacts from (Maven repository layout). "
        "If omitted, uses the remotecontent endpoint on the search URL."
    ),
)
@click.option(
    "--search-url",
    default=DEFAULT_BASE_URL,
    show_default=True,
    help="Search API base URL used for metadata resolution (ignored with --bare).",
)
@click.option(
    "--all",
    "download_all",
    is_flag=True,
    default=False,
    help="Download all available artifacts for the given GAV.",
)
@click.option(
    "-e",
    "--ext",
    "extensions",
    multiple=True,
    help="Artifact extension or classifier suffix (e.g. '.pom', '-sources.jar'). Repeatable.",
)
@click.option(
    "--pom",
    "include_pom",
    is_flag=True,
    default=False,
    help="Download the POM file ('.pom').",
)
@click.option(
    "--sources",
    "include_sources",
    is_flag=True,
    default=False,
    help="Download the sources JAR ('-sources.jar').",
)
@click.option(
    "--javadoc",
    "include_javadoc",
    is_flag=True,
    default=False,
    help="Download the javadoc JAR ('-javadoc.jar').",
)
@click.option(
    "-d",
    "--dir",
    "output_dir",
    type=click.Path(file_okay=False, path_type=Path),
    default=Path("."),
    show_default=True,
    help="Directory to write downloaded files into.",
)
@click.option(
    "--progress/--no-progress",
    default=None,
    help="Show download progress bars on stderr. Defaults to true if stderr is a tty.",
)
@click.option(
    "--verify/--no-verify",
    default=True,
    show_default=True,
    help="Verify downloaded files against remote checksum artifacts.",
)
@click.option(
    "--bare",
    is_flag=True,
    default=False,
    help=(
        "Skip metadata resolution and checksum verification; "
        "assume artifact path directly from GAV."
    ),
)
@click.argument("gav")
def download(
    download_url: str | None,
    search_url: str,
    download_all: bool,
    extensions: tuple[str, ...],
    include_pom: bool,
    include_sources: bool,
    include_javadoc: bool,
    output_dir: Path,
    progress: bool | None,
    verify: bool,
    bare: bool,
    gav: str,
) -> None:
    """Download artifacts for a Maven coordinate (<groupId:artifactId:version>)."""
    try:
        parsed_gav = GAV.parse(gav)
    except ValueError as exc:
        raise click.BadParameter(str(exc), param_hint="GAV") from exc

    effective_progress = _is_stderr_tty() if progress is None else progress
    err_console = Console(stderr=True)

    try:
        with MavenClient(base_url=search_url) as client:
            results = download_artifacts(
                parsed_gav,
                client,
                output_dir=output_dir,
                download_base_url=download_url,
                bare=bare,
                download_all=download_all,
                extensions=extensions,
                include_pom=include_pom,
                include_sources=include_sources,
                include_javadoc=include_javadoc,
                verify=verify,
                show_progress=effective_progress,
                console=err_console,
            )
    except ValueError as exc:
        raise click.UsageError(str(exc)) from exc
    except MavenClientError as exc:
        raise click.ClickException(str(exc)) from exc

    for item in results:
        status = (
            f"verified ({item.checksum_algorithm})"
            if item.verified and item.checksum_algorithm
            else "unverified"
        )
        err_console.print(
            f"[green]Downloaded[/green] {item.local_path} "
            f"({item.bytes_downloaded} bytes, {status})"
        )


@cli.command(cls=OptionalBoolFlagCommand)
@click.option(
    "-u",
    "--url",
    default=DEFAULT_BASE_URL,
    show_default=True,
    help="Maven Central API base URL for SHA-1 lookup.",
)
@click.option(
    "-o",
    "--output",
    default=None,
    help=(
        "Where to write JSON summary ('-' for stdout, or a file path). "
        "Defaults to none if stdout is a tty, otherwise '-'."
    ),
)
@click.option(
    "--no-output",
    is_flag=True,
    default=False,
    help="Disable writing JSON output.",
)
@click.option(
    "-p",
    "--pretty/--no-pretty",
    default=None,
    help=(
        "Display results in a pretty table on stderr (also accepts --pretty=true/false). "
        "Defaults to true if stderr is a tty."
    ),
)
@click.argument(
    "jars",
    nargs=-1,
    required=True,
    type=click.Path(exists=True, dir_okay=False, readable=True, path_type=Path),
)
def identify(
    url: str,
    output: str | None,
    no_output: bool,
    pretty: bool | None,
    jars: tuple[Path, ...],
) -> None:
    """Identify Maven coordinates for one or more local JAR files."""
    effective_output = _resolve_output_target(output, no_output)
    effective_pretty = _is_stderr_tty() if pretty is None else pretty
    err_console = Console(stderr=True)

    def warn(message: str) -> None:
        err_console.print(f"[yellow]Warning:[/yellow] {message}")

    results: list[IdentifyResult] = []
    try:
        with MavenClient(base_url=url) as client:
            for jar_path in jars:
                results.append(identify_jar(jar_path, client, warn=warn))
    except MavenClientError as exc:
        raise click.ClickException(str(exc)) from exc

    if effective_pretty:
        render_identify_table(results, console=err_console)

    if effective_output is not None:
        summary_json = json.dumps([res.to_dict() for res in results], indent=2)
        write_output(summary_json, effective_output)
