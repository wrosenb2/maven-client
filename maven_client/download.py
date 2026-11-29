import hashlib
import re
import sys
import tempfile
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit

import click
import requests
from rich.console import Console
from rich.progress import Progress

from .http import endpoint, get
from .search import SEARCH_URL, results, search_api

REMOTE_CONTENT_URL = "https://search.maven.org/remotecontent"
REPOSITORY_URL = "https://repo.maven.apache.org/maven2/"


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


@click.command()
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
