import hashlib
import json
import re
import sys
import tempfile
import zipfile
from datetime import UTC, datetime, timedelta
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit
from xml.etree import ElementTree

import click
import requests
from rich.console import Console
from rich.progress import Progress, SpinnerColumn, TextColumn
from rich.table import Table
from rich.text import Text

SEARCH_URL = "https://central.sonatype.com/"
REMOTE_CONTENT_URL = "https://search.maven.org/remotecontent"
REPOSITORY_URL = "https://repo.maven.apache.org/maven2/"


def get(url, **kwargs):
    response = None
    try:
        response = requests.get(url, timeout=(5, 30), **kwargs)
        response.raise_for_status()
        return response
    except requests.RequestException as exc:
        if response is not None:
            response.close()
        raise click.ClickException(str(exc)) from exc


def endpoint(base, path):
    return base.rstrip("/") + "/" + path


def search_api(base, query, *, wt="json", core="", rows=20, start=0):
    params = dict(q=query, wt=wt, rows=rows, start=start)
    if core:
        params["core"] = core
    with get(endpoint(base, "solrsearch/select"), params=params) as response:
        return response.content


def results(body, wt):
    try:
        if wt == "json":
            result = json.loads(body)["response"]
            docs = result["docs"]
            if not isinstance(docs, list) or any(not isinstance(doc, dict) for doc in docs):
                raise ValueError("invalid document list")
            return int(result["numFound"]), docs
        root = ElementTree.fromstring(body)
        if root.tag == "SolrWrappedResponse":
            return int(root.findtext("./response/numFound", "")), [
                {field.tag: field.text for field in doc if len(field) == 0}
                for doc in root.findall("./response/docs/docs")
            ]
        result = root.find("./result[@name='response']")
        if result is None:
            raise ValueError("missing response result")
        return int(result.attrib["numFound"]), [
            {field.attrib["name"]: field.text for field in doc if len(field) == 0}
            for doc in result.findall("doc")
        ]
    except (ValueError, KeyError, TypeError, ElementTree.ParseError) as exc:
        raise click.ClickException(f"Invalid search response: {exc}") from exc


def page_parts(body, wt):
    """Return the response envelope and its mutable document collection."""
    try:
        if wt == "json":
            root = json.loads(body)
            docs = root["response"]["docs"]
            if not isinstance(docs, list):
                raise ValueError("invalid document list")
            return root, docs
        root = ElementTree.fromstring(body)
        if root.tag == "SolrWrappedResponse":
            docs = root.find("./response/docs")
            if docs is None:
                if int(root.findtext("./response/numFound", "")) == 0:
                    return root, ElementTree.Element("docs")
                raise ValueError("missing document list")
            return root, docs
        docs = root.find("./result[@name='response']")
        if docs is None:
            raise ValueError("missing response result")
        return root, docs
    except (ValueError, KeyError, TypeError, ElementTree.ParseError) as exc:
        raise click.ClickException(f"Invalid search response: {exc}") from exc


def search_all_pages(url, query, *, wt, core, limit, offset, progress):
    first = None
    # Sonatype's portal uses a zero-based page number for Solr's start parameter.
    page_numbered = urlsplit(url).hostname == "central.sonatype.com"
    start, skip = divmod(offset, limit) if page_numbered else (offset, 0)
    consumed = offset - skip
    collected = 0
    pages = 0
    interactive = progress and sys.stderr.isatty()
    with Progress(
        SpinnerColumn(), TextColumn("{task.description}"),
        console=Console(stderr=True), disable=not interactive,
    ) as display:
        task = display.add_task("Searching Maven Central…", total=None)
        while True:
            body = search_api(url, query, wt=wt, core=core, rows=limit, start=start)
            total, docs = results(body, wt)
            root, collection = page_parts(body, wt)
            if first is None:
                first, combined = root, collection
                if page_numbered:
                    if wt == "json":
                        first["response"]["start"] = offset
                    elif first.tag == "SolrWrappedResponse":
                        response = first.find("response")
                        position = response.find("start")
                        if position is None:
                            position = ElementTree.SubElement(response, "start")
                        position.text = str(offset)
                    else:
                        combined.set("start", str(offset))
                del combined[:skip]
            else:
                combined.extend(collection)
            pages += 1
            consumed += len(docs)
            collected += max(0, len(docs) - skip)
            start += 1 if page_numbered else len(docs)
            skip = 0
            message = f"Fetched {pages} page(s), {collected} result(s)"
            if interactive:
                display.update(task, description=message)
            elif progress:
                click.echo(message, err=True)
            if not docs or consumed >= total:
                break
    if wt == "json":
        return (json.dumps(first) + "\n").encode()
    return ElementTree.tostring(first, encoding="utf-8", xml_declaration=True)


class PrettyCommand(click.Command):
    def parse_args(self, ctx, args):
        rewritten = []
        index = 0
        while index < len(args):
            arg = args[index]
            if arg == "--":
                rewritten.extend(args[index:])
                break
            if arg in ("-p", "--pretty"):
                value = args[index + 1].lower() if index + 1 < len(args) else ""
                if value in {"true", "false", "yes", "no", "1", "0", "on", "off", "t", "f", "y", "n"}:
                    rewritten.append(f"--pretty={value}")
                    index += 2
                    continue
                arg = "--pretty=true"
            elif arg.startswith("-p="):
                arg = "--pretty=" + arg[3:]
            elif arg == "--no-pretty":
                arg = "--pretty=false"
            rewritten.append(arg)
            if arg in {"-u", "--url", "-q", "--query", "--wt", "--core", "-n",
                       "--limit", "-m", "--offset", "-o", "--output"} and index + 1 < len(args):
                index += 1
                rewritten.append(args[index])
            index += 1
        return super().parse_args(ctx, rewritten)


def output_options(command):
    options = [
        click.option("-o", "--output", type=click.Path(dir_okay=False, allow_dash=True)),
        click.option("--no-output", is_flag=True),
        click.option("-p", "--pretty", type=click.BOOL, metavar="[BOOL]"),
        click.option("--no-pretty", is_flag=True, expose_value=False),
    ]
    for option in reversed(options):
        command = option(command)
    return command


def output_settings(output, no_output, pretty):
    if output is not None and no_output:
        raise click.UsageError("--output and --no-output are mutually exclusive")
    if output is None and not no_output and not sys.stdout.isatty():
        output = "-"
    return output, sys.stderr.isatty() if pretty is None else pretty


def write_output(output, body):
    if output == "-":
        click.echo(body, nl=False)
    elif output is not None:
        try:
            Path(output).write_bytes(body)
        except OSError as exc:
            raise click.ClickException(str(exc)) from exc


def show_table(columns, rows, *, caption=None):
    table = Table(caption=caption)
    for _, label in columns:
        table.add_column(label)
    for row in rows:
        table.add_row(*(Text(str(row.get(key) or "")) for key, _ in columns))
    Console(stderr=True).print(table)


def release_time(doc):
    try:
        timestamp = doc["timestamp"]
        if isinstance(timestamp, bool) or not isinstance(timestamp, (int, str)):
            return None
        return datetime(1970, 1, 1, tzinfo=UTC) + timedelta(milliseconds=int(timestamp))
    except (KeyError, ValueError, OverflowError):
        return None


def search_table_rows(docs):
    dated = [(release_time(doc), doc) for doc in docs]
    dated.sort(key=lambda item: item[0] or datetime.min.replace(tzinfo=UTC), reverse=True)
    return [
        dict(doc, version=doc.get("v") or doc.get("latestVersion"),
             release_date=released.date().isoformat() if released else "")
        for released, doc in dated
    ]


@click.group()
def main():
    """Search Maven Central, download artifacts, and identify JARs."""


@main.command(cls=PrettyCommand)
@click.option("-u", "--url", default=SEARCH_URL, show_default=True)
@click.option("-q", "--query", "components", multiple=True)
@click.option("--wt", type=click.Choice(["json", "xml"]), default="json", show_default=True)
@click.option("--core")
@click.option("-n", "--limit", type=click.IntRange(min=1), default=20, show_default=True)
@click.option("-m", "--offset", type=click.IntRange(min=0), default=0, show_default=True)
@click.option("--all-pages", is_flag=True, help="Fetch every result starting at the offset.")
@click.option("--progress/--no-progress", default=True, show_default=True, help="Show pagination progress on stderr.")
@output_options
@click.argument("query", required=False)
def search(url, components, wt, core, limit, offset, all_pages, progress, output, no_output, pretty, query):
    """Search Maven Central with a Solr query."""
    parts = [part for part in (*components, query) if part and part.strip()]
    if not parts:
        raise click.UsageError("Supply at least one query component")
    query = " AND ".join(parts)
    output, pretty = output_settings(output, no_output, pretty)
    if core is None:
        fields = re.findall(r'(?<!\\)"(?:\\.|[^"\\])*"|(?:^|[\s(])([gav]):', query)
        core = "gav" if {"g", "a"} <= set(fields) and "v" not in fields else ""
    if all_pages:
        body = search_all_pages(url, query, wt=wt, core=core, limit=limit, offset=offset, progress=progress)
    else:
        body = search_api(url, query, wt=wt, core=core, rows=limit, start=offset)
    if pretty:
        count, docs = results(body, wt)
        show_table(
            [("g", "Group"), ("a", "Artifact"), ("version", "Version"),
             ("p", "Packaging"), ("release_date", "Release date")],
            search_table_rows(docs),
            caption=f"{count} matches",
        )
    write_output(output, body)


def coordinates(gav):
    parts = gav.split(":")
    if len(parts) != 3 or any(
        not re.fullmatch(r"[A-Za-z0-9_.+-]+", part) or part in {".", ".."}
        for part in parts
    ) or any(not segment for segment in parts[0].split(".")):
        raise click.BadParameter("expected group:artifact:version", param_hint="GAV")
    return parts


class DirectoryLinks(HTMLParser):
    def __init__(self):
        super().__init__()
        self.names = set()

    def handle_starttag(self, tag, attrs):
        href = dict(attrs).get("href")
        if tag == "a" and href:
            parsed = urlsplit(href)
            name = unquote(parsed.path)
            if not (parsed.scheme or parsed.netloc or parsed.query or parsed.fragment):
                if re.fullmatch(r"[A-Za-z0-9_.+-]+", name):
                    self.names.add(name)


def artifact_names(repository, directory, stem):
    with get(endpoint(repository, directory + "/")) as response:
        links = DirectoryLinks()
        links.feed(response.text)
    checksums = (".md5", ".sha1", ".sha256", ".sha512")
    names = sorted(
        name for name in links.names
        if name.startswith((stem + ".", stem + "-")) and not name.endswith(checksums)
    )
    if not names:
        raise click.ClickException("Repository did not provide a version directory listing with artifacts")
    return names


def fetch_artifact(repository, path, **kwargs):
    if repository:
        return get(endpoint(repository, quote(path, safe="/")), **kwargs)
    return get(REMOTE_CONTENT_URL, params={"filepath": path}, **kwargs)


def checksum(repository, path):
    for algorithm in ("sha256", "sha1"):
        try:
            with fetch_artifact(repository, f"{path}.{algorithm}") as response:
                value = response.text.strip().split(maxsplit=1)
        except click.ClickException as exc:
            cause = exc.__cause__
            if isinstance(cause, requests.HTTPError) and cause.response is not None and cause.response.status_code == 404:
                continue
            raise
        digest = hashlib.new(algorithm)
        if not value or not re.fullmatch(rf"[0-9a-fA-F]{{{digest.digest_size * 2}}}", value[0]):
            raise click.ClickException(f"Invalid {algorithm} checksum for {path}")
        return digest, value[0].lower()
    raise click.ClickException(f"No checksum available for {path}")


def save_artifact(repository, path, destination, verify, progress):
    digest, expected = checksum(repository, path) if verify else (None, None)
    temporary = None
    task = None
    try:
        with fetch_artifact(repository, path, stream=True) as response:
            length = response.headers.get("Content-Length", "")
            task = progress.add_task(destination.name, total=int(length) if length.isdecimal() else None)
            with tempfile.NamedTemporaryFile(dir=destination.parent, delete=False) as stream:
                temporary = Path(stream.name)
                for chunk in response.iter_content(chunk_size=128 * 1024):
                    stream.write(chunk)
                    if digest is not None:
                        digest.update(chunk)
                    progress.advance(task, len(chunk))
        if digest is not None and digest.hexdigest() != expected:
            raise click.ClickException(f"Checksum mismatch for {destination.name}")
        temporary.replace(destination)
    except (OSError, requests.RequestException) as exc:
        raise click.ClickException(str(exc)) from exc
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
        if task is not None:
            progress.remove_task(task)


@main.command()
@click.option("-u", "--url", help="Direct Maven repository base URL.")
@click.option("--all", "all_artifacts", is_flag=True)
@click.option("--artifact", "suffixes", multiple=True, help="Select a suffix such as .pom or -sources.jar.")
@click.option("-o", "--output-dir", type=click.Path(file_okay=False, path_type=Path), default=".", show_default=True)
@click.option("--progress/--no-progress", default=None)
@click.option("--verify/--no-verify", default=True, show_default=True)
@click.option("--bare", is_flag=True, help="Download the primary JAR directly.")
@click.argument("gav")
def download(url, all_artifacts, suffixes, output_dir, progress, verify, bare, gav):
    """Download files for an exact group:artifact:version."""
    group, artifact, version = coordinates(gav)
    if (all_artifacts and suffixes) or (bare and (all_artifacts or suffixes)):
        raise click.UsageError("--bare, --all and --artifact select mutually exclusive modes")
    if any(not re.fullmatch(r"[.-][A-Za-z0-9_.+-]+", suffix) for suffix in suffixes):
        raise click.BadParameter("expected an artifact suffix such as .pom", param_hint="--artifact")
    directory = f"{group.replace('.', '/')}/{artifact}/{version}"
    stem = f"{artifact}-{version}"
    if not bare and not url:
        query = f'g:"{group}" AND a:"{artifact}" AND v:"{version}"'
        count, _ = results(search_api(SEARCH_URL, query, core="gav", rows=1), "json")
        if count == 0:
            raise click.ClickException(f"Coordinates not found in Maven Central: {gav}")
    names = (
        artifact_names(url or REPOSITORY_URL, quote(directory, safe="/"), stem)
        if all_artifacts else [stem + suffix for suffix in dict.fromkeys(suffixes or (".jar",))]
    )
    try:
        output_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise click.ClickException(str(exc)) from exc
    enabled = sys.stderr.isatty() if progress is None else progress
    with Progress(console=Console(stderr=True), disable=not enabled) as display:
        for name in names:
            save_artifact(url, f"{directory}/{name}", output_dir / name, verify and not bare, display)


def read_properties(data):
    # Java properties use ISO-8859-1 with optional Unicode escapes.
    properties = {}
    logical = ""
    for physical in data.decode("latin-1").splitlines():
        logical += physical.lstrip()
        trailing = len(logical) - len(logical.rstrip("\\"))
        if trailing % 2:
            logical = logical[:-1]
            continue
        if logical and not logical.startswith(("#", "!")):
            match = re.fullmatch(r"([^\s=:]+)(?:\s*[=:]\s*|\s+)(.*)", logical)
            if match:
                key, value = match.groups()
                properties[key] = re.sub(
                    r"\\(?:u([0-9a-fA-F]{4})|(.))",
                    lambda escape: chr(int(escape[1], 16)) if escape[1] else
                    {"t": "\t", "n": "\n", "r": "\r", "f": "\f"}.get(escape[2], escape[2]),
                    value,
                )
        logical = ""
    return properties


def embedded_coordinates(path):
    candidates = set()
    with zipfile.ZipFile(path) as jar:
        for entry in jar.infolist():
            match = re.fullmatch(r"META-INF/maven/([^/]+)/([^/]+)/pom\.properties", entry.filename)
            if match:
                props = read_properties(jar.read(entry))
                group, artifact = match.groups()
                if props.get("groupId") == group and props.get("artifactId") == artifact and props.get("version"):
                    candidates.add((group, artifact, props["version"]))
    if len(candidates) > 1:
        matching = {gav for gav in candidates if path.name == f"{gav[1]}-{gav[2]}.jar"}
        if len(matching) == 1:
            return matching.pop()
        click.echo(f"Warning: ambiguous embedded Maven coordinates in {path}", err=True)
        return None
    return next(iter(candidates), None)


def identify_jar(path, url):
    result = {"path": str(path)}
    try:
        gav = embedded_coordinates(path)
        source = "pom.properties"
        if gav is None:
            source = "sha1"
            with path.open("rb") as stream:
                sha1 = hashlib.file_digest(stream, "sha1").hexdigest()
            count, docs = results(search_api(url, f"1:{sha1}", rows=2), "json")
            if count > 1:
                raise click.ClickException("SHA-1 lookup returned multiple matches")
            if count == 0:
                return dict(result, status="unidentified")
            try:
                gav = tuple(docs[0][field] for field in ("g", "a", "v"))
                if not all(isinstance(value, str) and value for value in gav):
                    raise ValueError("empty coordinates")
            except (IndexError, KeyError, ValueError) as exc:
                raise click.ClickException("SHA-1 match is missing coordinates") from exc
        group, artifact, version = gav
        return dict(result, status="identified", source=source, group=group, artifact=artifact, version=version)
    except (OSError, zipfile.BadZipFile, RuntimeError, click.ClickException) as exc:
        click.echo(f"Error: {path}: {exc}", err=True)
        return dict(result, status="error", error=str(exc))


@main.command(cls=PrettyCommand)
@click.option("-u", "--url", default=SEARCH_URL, show_default=True)
@output_options
@click.argument("jars", nargs=-1, required=True, type=click.Path(path_type=Path))
def identify(url, output, no_output, pretty, jars):
    """Identify one or more JARs by their Maven coordinates."""
    output, pretty = output_settings(output, no_output, pretty)
    summary = [identify_jar(path, url) for path in jars]
    if pretty:
        show_table(
            [("path", "JAR"), ("status", "Status"), ("group", "Group"), ("artifact", "Artifact"),
             ("version", "Version"), ("source", "Source")],
            summary,
        )
    write_output(output, (json.dumps(summary, indent=2) + "\n").encode())
    if any(result["status"] != "identified" for result in summary):
        raise click.exceptions.Exit(1)


if __name__ == "__main__":
    main()
