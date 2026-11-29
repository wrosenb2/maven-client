"""Downloading artifacts for a GAV from a Maven repository."""

from __future__ import annotations

import hashlib
import html
import os
import re
from contextlib import nullcontext
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

import requests
from rich.progress import (
    BarColumn,
    DownloadColumn,
    Progress,
    TextColumn,
    TimeRemainingColumn,
    TransferSpeedColumn,
)

from maven_client.coords import Coordinates, artifact_url, is_repo_layout
from maven_client.http import MavenClientError, describe_error
from maven_client.search import SearchClient

# Search API packaging -> file extension of the primary artifact.
PACKAGING_EXTENSIONS = {"pom": "pom", "war": "war", "ear": "ear", "aar": "aar", "rar": "rar"}
# Checksum files to try, strongest first.
CHECKSUM_ALGORITHMS = ("sha512", "sha256", "sha1", "md5")
# Files in a version directory that are not artifacts in their own right.
METADATA_SUFFIXES = (".md5", ".sha1", ".sha256", ".sha512", ".asc")

_HREF_RE = re.compile(r"""href\s*=\s*["']([^"']+)["']""", re.IGNORECASE)
_HEX_RE = re.compile(r"^[0-9a-fA-F]+$")
_CHUNK = 64 * 1024

Warn = Callable[[str], None]


@dataclass
class DownloadResult:
    name: str
    status: str  # downloaded | skipped | failed
    path: Path | None = None
    size: int | None = None
    checksum: str | None = None  # algorithm used for verification
    message: str | None = None


def extension_for_packaging(packaging: str | None) -> str:
    return PACKAGING_EXTENSIONS.get(packaging or "", "jar")


def lookup_doc(search: SearchClient, coords: Coordinates) -> dict[str, Any] | None:
    query = f"g:{coords.group_id} AND a:{coords.artifact_id} AND v:{coords.version}"
    page = search.find(query, rows=5)
    for doc in page.docs:
        if (doc.get("g"), doc.get("a"), doc.get("v")) == (
            coords.group_id,
            coords.artifact_id,
            coords.version,
        ):
            return doc
    return None


def select_artifacts(
    coords: Coordinates,
    primary_extension: str,
    *,
    pom: bool = False,
    sources: bool = False,
    javadoc: bool = False,
    classifiers: tuple[str, ...] | list[str] = (),
) -> list[str]:
    names = [coords.file_name(primary_extension, coords.classifier)]
    if pom:
        names.append(coords.file_name("pom"))
    if sources:
        names.append(coords.file_name("jar", "sources"))
    if javadoc:
        names.append(coords.file_name("jar", "javadoc"))
    names.extend(coords.file_name("jar", c) for c in classifiers)
    return list(dict.fromkeys(names))


def parse_listing(text: str, coords: Coordinates) -> list[str]:
    """Extract artifact file names for ``coords`` from an HTML directory listing."""
    prefix = coords.base_name
    names = []
    for href in _HREF_RE.findall(text):
        name = html.unescape(href).split("?", 1)[0].split("#", 1)[0].rstrip("/").rsplit("/", 1)[-1]
        if not name.startswith(prefix) or name[len(prefix) : len(prefix) + 1] not in (".", "-"):
            continue
        if name.endswith(METADATA_SUFFIXES):
            continue
        names.append(name)
    return sorted(set(names))


def discover_all(
    session: requests.Session,
    repo_url: str,
    coords: Coordinates,
    doc: dict[str, Any] | None,
    warn: Warn,
) -> list[str]:
    """Find every artifact of a version: directory listing first, then the search ``ec`` field."""
    if is_repo_layout(repo_url):
        url = artifact_url(repo_url, coords.dir_path() + "/")
        try:
            resp = session.get(url)
            if resp.ok:
                names = parse_listing(resp.text, coords)
                if names:
                    return names
            else:
                warn(f"directory listing unavailable (HTTP {resp.status_code}): {url}")
        except requests.RequestException as exc:
            warn(f"directory listing unavailable: {describe_error(exc)}")
    ec = (doc or {}).get("ec") or []
    names = [f"{coords.base_name}{suffix}" for suffix in ec if isinstance(suffix, str)]
    if names:
        return list(dict.fromkeys(names))
    raise MavenClientError(
        f"could not determine the artifacts of {coords.gav}: "
        "no directory listing and no artifact list in search results"
    )


def fetch_checksum(session: requests.Session, url: str) -> tuple[str, str] | None:
    """Return ``(algorithm, hexdigest)`` from the first available checksum file."""
    for algo in CHECKSUM_ALGORITHMS:
        try:
            resp = session.get(f"{url}.{algo}")
        except requests.RequestException:
            continue
        if not resp.ok:
            continue
        tokens = resp.text.split()
        if not tokens:
            continue
        digest = tokens[0].lower()
        if _HEX_RE.match(digest) and len(digest) == hashlib.new(algo).digest_size * 2:
            return algo, digest
    return None


def make_progress(enabled: bool) -> Progress:
    from maven_client.render import err_console

    return Progress(
        TextColumn("[cyan]{task.description}"),
        BarColumn(),
        DownloadColumn(),
        TransferSpeedColumn(),
        TimeRemainingColumn(),
        console=err_console,
        disable=not enabled,
    )


class Downloader:
    def __init__(
        self,
        session: requests.Session,
        repo_url: str,
        output_dir: Path,
        *,
        verify: bool = True,
        force: bool = False,
        progress: Progress | None = None,
        warn: Warn = lambda _msg: None,
    ):
        self.session = session
        self.repo_url = repo_url
        self.output_dir = output_dir
        self.verify = verify
        self.force = force
        self.progress = progress
        self.warn = warn

    def download_all(self, coords: Coordinates, names: list[str]) -> list[DownloadResult]:
        self.output_dir.mkdir(parents=True, exist_ok=True)
        with self.progress if self.progress is not None else nullcontext():
            return [self.download(coords, name) for name in names]

    def download(self, coords: Coordinates, name: str) -> DownloadResult:
        dest = self.output_dir / name
        if dest.exists() and not self.force:
            return DownloadResult(
                name, "skipped", dest, dest.stat().st_size, message="already exists (use --force)"
            )
        url = artifact_url(self.repo_url, coords.file_path(name))
        part = dest.with_name(dest.name + ".part")
        try:
            return self._download(name, url, dest, part)
        except requests.RequestException as exc:
            return DownloadResult(name, "failed", message=describe_error(exc))
        except OSError as exc:
            return DownloadResult(name, "failed", message=str(exc))
        finally:
            part.unlink(missing_ok=True)

    def _download(self, name: str, url: str, dest: Path, part: Path) -> DownloadResult:
        expected = fetch_checksum(self.session, url) if self.verify else None
        hasher = hashlib.new(expected[0]) if expected else None

        with self.session.get(url, stream=True) as resp:
            if resp.status_code == 404:
                return DownloadResult(name, "failed", message=f"not found (HTTP 404): {url}")
            if not resp.ok:
                return DownloadResult(name, "failed", message=f"HTTP {resp.status_code}: {url}")
            total = resp.headers.get("Content-Length")
            task = None
            if self.progress is not None:
                task = self.progress.add_task(name, total=int(total) if total else None)
            size = 0
            with part.open("wb") as fh:
                for chunk in resp.iter_content(_CHUNK):
                    fh.write(chunk)
                    size += len(chunk)
                    if hasher:
                        hasher.update(chunk)
                    if task is not None:
                        self.progress.advance(task, len(chunk))

        if expected and hasher:
            algo, want = expected
            got = hasher.hexdigest()
            if got != want:
                return DownloadResult(
                    name,
                    "failed",
                    size=size,
                    checksum=algo,
                    message=f"{algo} mismatch: expected {want}, got {got}",
                )
        message = None
        if self.verify and not expected:
            message = "no checksum available; not verified"
            self.warn(f"{name}: {message}")
        os.replace(part, dest)
        return DownloadResult(
            name, "downloaded", dest, size, checksum=expected[0] if expected else None, message=message
        )
