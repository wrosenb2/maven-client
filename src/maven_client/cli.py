"""Command-line interface."""

from __future__ import annotations

import json
from pathlib import Path

import click
from rich.progress import Progress, SpinnerColumn, TextColumn

from maven_client import __version__
from maven_client.coords import parse_gav
from maven_client.download import (
    Downloader,
    discover_all,
    extension_for_packaging,
    lookup_doc,
    make_progress,
    select_artifacts,
)
from maven_client.http import MavenClientError, make_session
from maven_client.identify import identify_jar
from maven_client.options import (
    DEFAULT_REPO_URL,
    DEFAULT_SEARCH_URL,
    output_options,
    pretty_option,
    progress_option,
    resolve_output,
    resolve_pretty,
    resolve_progress,
    timeout_option,
    write_output,
)
from maven_client.render import (
    download_table,
    err_console,
    error,
    identify_table,
    search_table,
    warn,
)
from maven_client.search import SearchClient, SearchResult, build_query, infer_core, search


@click.group(context_settings={"help_option_names": ["-h", "--help"]})
@click.version_option(__version__, prog_name="maven-client")
def main() -> None:
    """Search, download, and identify Java packages on Maven Central."""


# --------------------------------------------------------------------------- search


@main.command("search")
@click.argument("query", required=False)
@click.option("-u", "--url", default=DEFAULT_SEARCH_URL, show_default=True, help="API base URL.")
@click.option(
    "-q",
    "--query",
    "components",
    multiple=True,
    metavar="TEXT",
    help="Query component; repeatable, joined with ' AND '.",
)
@click.option(
    "--wt", type=click.Choice(["json", "xml"]), default="json", show_default=True, help="Response format."
)
@click.option(
    "--core",
    default=None,
    help="The 'core' parameter. [default: 'gav' if the query has g: and a: but no v:, else unset]",
)
@click.option(
    "-n", "--limit", type=click.IntRange(min=1), default=20, show_default=True, help="Rows per request."
)
@click.option(
    "-m",
    "--offset",
    type=click.IntRange(min=0),
    default=0,
    show_default=True,
    help="The 'start' parameter, sent verbatim.",
)
@output_options
@pretty_option
@click.option("--all-pages", is_flag=True, help="Keep requesting pages until results are exhausted.")
@click.option(
    "--page-mode",
    type=click.Choice(["auto", "page", "offset"]),
    default="auto",
    show_default=True,
    help="How --all-pages advances 'start': as a page index, a row offset, or auto-detected.",
)
@progress_option
@timeout_option
def search_cmd(
    query: str | None,
    url: str,
    components: tuple[str, ...],
    wt: str,
    core: str | None,
    limit: int,
    offset: int,
    output: str | None,
    no_output: bool,
    pretty: bool | None,
    all_pages: bool,
    page_mode: str,
    progress: bool | None,
    timeout: float,
) -> None:
    """Search Maven Central.

    QUERY and each -q component use the search API's query syntax, e.g.
    'g:com.google.inject', 'a:guice', 'v:5.1.0', 'p:jar', 'l:sources',
    'c:ClassName', 'fc:fully.qualified.ClassName', '1:<sha1>'.
    """
    try:
        q = build_query(query, components)
    except ValueError as exc:
        raise click.UsageError(str(exc)) from exc
    target = resolve_output(output, no_output)
    show_table = resolve_pretty(pretty)
    show_progress = all_pages and resolve_progress(progress)
    if core is None:
        core = infer_core(q)

    client = SearchClient(make_session(timeout), url)
    try:
        with _search_progress(show_progress, offset == 0) as on_page:
            result = search(
                client,
                q,
                rows=limit,
                start=offset,
                wt=wt,
                core=core,
                all_pages=all_pages,
                page_mode=page_mode,  # type: ignore[arg-type]
                on_page=on_page,
            )
    except MavenClientError as exc:
        raise click.ClickException(str(exc)) from exc

    write_output(target, result.to_bytes())
    if show_table:
        err_console.print(search_table(result.docs, result.num_found))


class _search_progress:
    """Context manager yielding an on_page callback that drives an indeterminate progress display."""

    def __init__(self, enabled: bool, total_known: bool):
        self.enabled = enabled
        self.total_known = total_known
        self.progress: Progress | None = None

    def __enter__(self):
        if not self.enabled:
            return None
        self.progress = Progress(
            SpinnerColumn(),
            TextColumn("{task.description}"),
            console=err_console,
            transient=True,
        )
        self.progress.start()
        task = self.progress.add_task("searching...", total=None)

        def on_page(result: SearchResult) -> None:
            total = f" / {result.num_found}" if self.total_known else ""
            self.progress.update(
                task,
                description=f"fetched {len(result.selected)}{total} results ({len(result.pages)} pages)",
            )

        return on_page

    def __exit__(self, *exc) -> None:
        if self.progress is not None:
            self.progress.stop()


# --------------------------------------------------------------------------- download


@main.command()
@click.argument("coordinates", metavar="G:A[:EXT[:CLASSIFIER]]:V")
@click.option(
    "-u",
    "--url",
    default=DEFAULT_REPO_URL,
    show_default=True,
    help="Repository base URL. A URL containing '?' (e.g. .../remotecontent?filepath=) "
    "gets the artifact path appended verbatim.",
)
@click.option(
    "-s",
    "--search-url",
    default=DEFAULT_SEARCH_URL,
    show_default=True,
    help="Search API base URL, used to resolve packaging and artifact lists.",
)
@click.option("-a", "--all", "all_", is_flag=True, help="Download every artifact of this version.")
@click.option("--pom", is_flag=True, help="Also download the .pom.")
@click.option("--sources", is_flag=True, help="Also download the -sources.jar.")
@click.option("--javadoc", is_flag=True, help="Also download the -javadoc.jar.")
@click.option(
    "-c", "--classifier", "classifiers", multiple=True, metavar="NAME", help="Also download <a>-<v>-NAME.jar; repeatable."
)
@click.option(
    "-d",
    "--output-dir",
    type=click.Path(file_okay=False, path_type=Path),
    default=Path("."),
    show_default=True,
    help="Directory to write files to (created if missing).",
)
@click.option("-f", "--force", is_flag=True, help="Overwrite files that already exist.")
@click.option("--verify/--no-verify", default=True, show_default=True, help="Verify downloads against checksum files.")
@click.option(
    "--bare",
    is_flag=True,
    help="No resolution or verification: download the path implied by the coordinates.",
)
@progress_option
@pretty_option
@timeout_option
def download(
    coordinates: str,
    url: str,
    search_url: str,
    all_: bool,
    pom: bool,
    sources: bool,
    javadoc: bool,
    classifiers: tuple[str, ...],
    output_dir: Path,
    force: bool,
    verify: bool,
    bare: bool,
    progress: bool | None,
    pretty: bool | None,
    timeout: float,
) -> None:
    """Download artifacts for the given coordinates.

    By default only the primary artifact (usually the jar) is downloaded. Saved
    file paths are printed to stdout, one per line.
    """
    try:
        coords = parse_gav(coordinates)
    except ValueError as exc:
        raise click.BadParameter(str(exc), param_hint="COORDINATES") from exc
    if bare and all_:
        raise click.UsageError("--bare cannot be combined with --all (it requires resolution)")
    show_table = resolve_pretty(pretty)
    session = make_session(timeout)

    doc = None
    if not bare:
        try:
            doc = lookup_doc(SearchClient(session, search_url), coords)
            if doc is None:
                warn(f"{coords.gav} not found in the search index; assuming defaults")
        except MavenClientError as exc:
            warn(f"search lookup failed ({exc}); assuming defaults")

    primary_ext = coords.extension or extension_for_packaging(doc.get("p") if doc else None)
    try:
        if all_:
            names = discover_all(session, url, coords, doc, warn)
        else:
            names = select_artifacts(
                coords, primary_ext, pom=pom, sources=sources, javadoc=javadoc, classifiers=classifiers
            )
    except MavenClientError as exc:
        raise click.ClickException(str(exc)) from exc

    downloader = Downloader(
        session,
        url,
        output_dir,
        verify=verify and not bare,
        force=force,
        progress=make_progress(resolve_progress(progress)),
        warn=warn,
    )
    try:
        results = downloader.download_all(coords, names)
    except OSError as exc:
        raise click.ClickException(str(exc)) from exc

    for r in results:
        if r.path is not None:
            click.echo(str(r.path))
    if show_table:
        err_console.print(download_table(results))
    failed = [r for r in results if r.status == "failed"]
    if failed:
        if not show_table:
            for r in failed:
                error(f"{r.name}: {r.message}")
        raise SystemExit(1)


# --------------------------------------------------------------------------- identify


@main.command()
@click.argument(
    "jars", nargs=-1, required=True, type=click.Path(exists=True, dir_okay=False, path_type=Path)
)
@click.option("-u", "--url", default=DEFAULT_SEARCH_URL, show_default=True, help="Search API base URL.")
@click.option("--offline", is_flag=True, help="Only inspect the jar; skip the SHA-1 lookup.")
@output_options
@pretty_option
@timeout_option
def identify(
    jars: tuple[Path, ...],
    url: str,
    offline: bool,
    output: str | None,
    no_output: bool,
    pretty: bool | None,
    timeout: float,
) -> None:
    """Identify the Maven coordinates of jar files.

    Uses embedded META-INF/maven/<g>/<a>/pom.properties when unambiguous,
    otherwise looks up the file's SHA-1 on Maven Central. Exits 1 unless every
    jar was identified.
    """
    target = resolve_output(output, no_output)
    show_table = resolve_pretty(pretty)
    client = None if offline else SearchClient(make_session(timeout), url)

    results = [identify_jar(jar, client, warn) for jar in jars]

    payload = json.dumps([r.to_json() for r in results], indent=2) + "\n"
    write_output(target, payload.encode())
    if show_table:
        err_console.print(identify_table(results))
    if any(r.status != "identified" for r in results):
        raise SystemExit(1)
