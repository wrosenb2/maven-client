"""Artifact resolution, streaming download, and checksum verification."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import tempfile

from rich.console import Console
from rich.progress import (
    BarColumn,
    DownloadColumn,
    Progress,
    TextColumn,
    TimeRemainingColumn,
    TransferSpeedColumn,
)

from maven_client.api import (
    ChecksumMismatchError,
    MavenClient,
    MavenClientError,
)
from maven_client.coordinates import GAV, normalize_extension

_CHUNK_SIZE = 65536
_CHECKSUM_ALGORITHMS = ("sha256", "sha1", "md5")


@dataclass(slots=True)
class DownloadResult:
    """Result metadata for a single downloaded artifact file."""

    extension: str
    remote_path: str
    local_path: Path
    bytes_downloaded: int
    verified: bool
    checksum_algorithm: str | None = None


def _deduplicate(items: Sequence[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for item in items:
        if item not in seen:
            seen.add(item)
            result.append(item)
    return result


def resolve_extensions(
    gav: GAV,
    client: MavenClient,
    *,
    bare: bool = False,
    download_all: bool = False,
    extensions: Sequence[str] = (),
    include_pom: bool = False,
    include_sources: bool = False,
    include_javadoc: bool = False,
) -> list[str]:
    """Determine the list of artifact extensions/classifiers to download for a GAV."""
    requested: list[str] = [normalize_extension(ext) for ext in extensions]
    if include_pom:
        requested.append(".pom")
    if include_sources:
        requested.append("-sources.jar")
    if include_javadoc:
        requested.append("-javadoc.jar")
    requested = _deduplicate(requested)

    if bare:
        if download_all:
            raise ValueError(
                "--all cannot be used together with --bare because metadata resolution is disabled."
            )
        return requested if requested else [".jar"]

    doc = client.resolve_gav(gav)
    available_raw = doc.get("ec")
    available: list[str] = (
        [str(item) for item in available_raw if isinstance(item, str) and item.strip()]
        if isinstance(available_raw, list)
        else []
    )

    if download_all:
        if not available:
            return [".jar"]
        return _deduplicate(available)

    if requested:
        return requested

    if not available or ".jar" in available:
        return [".jar"]

    packaging = doc.get("p")
    if isinstance(packaging, str) and packaging.strip():
        primary = normalize_extension(packaging)
        if primary in available:
            return [primary]

    return [".jar"]


def _download_single(
    client: MavenClient,
    gav: GAV,
    ext: str,
    output_dir: Path,
    *,
    download_base_url: str | None,
    verify: bool,
    progress: Progress | None,
) -> DownloadResult:
    remote_path = gav.artifact_path(ext)
    filename = gav.artifact_filename(ext)
    dest_path = output_dir / filename

    response = client.stream_download(remote_path, download_base_url=download_base_url)
    total_header = response.headers.get("Content-Length")
    total_bytes: int | None = None
    if total_header is not None:
        try:
            parsed_len = int(total_header)
            if parsed_len >= 0:
                total_bytes = parsed_len
        except ValueError:
            total_bytes = None

    hashers = {algo: hashlib.new(algo) for algo in _CHECKSUM_ALGORITHMS} if verify else {}
    bytes_downloaded = 0
    tmp_path: Path | None = None
    task_id = (
        progress.add_task(filename, total=total_bytes)
        if progress is not None
        else None
    )

    try:
        with response:
            with tempfile.NamedTemporaryFile(
                dir=output_dir,
                prefix=f".{filename}.",
                suffix=".part",
                delete=False,
            ) as tmp_file:
                tmp_path = Path(tmp_file.name)
                for chunk in response.iter_content(chunk_size=_CHUNK_SIZE):
                    if not chunk:
                        continue
                    tmp_file.write(chunk)
                    bytes_downloaded += len(chunk)
                    for hasher in hashers.values():
                        hasher.update(chunk)
                    if progress is not None and task_id is not None:
                        progress.update(task_id, advance=len(chunk))

        if progress is not None and task_id is not None and total_bytes is None:
            progress.update(task_id, total=bytes_downloaded, completed=bytes_downloaded)

        verified = False
        matched_algo: str | None = None
        if verify:
            expected_digest: str | None = None
            for algo in _CHECKSUM_ALGORITHMS:
                expected_digest = client.fetch_checksum(
                    remote_path,
                    algo,
                    download_base_url=download_base_url,
                )
                if expected_digest is not None:
                    matched_algo = algo
                    break

            if expected_digest is None or matched_algo is None:
                raise MavenClientError(
                    f"No remote checksum ({', '.join(_CHECKSUM_ALGORITHMS)}) found for "
                    f"{remote_path}. Re-run with --no-verify to skip checksum verification."
                )

            actual_digest = hashers[matched_algo].hexdigest().lower()
            if actual_digest != expected_digest.lower():
                raise ChecksumMismatchError(
                    filepath=remote_path,
                    algorithm=matched_algo,
                    expected=expected_digest.lower(),
                    actual=actual_digest,
                )
            verified = True

        assert tmp_path is not None
        os.replace(tmp_path, dest_path)
        tmp_path = None
        return DownloadResult(
            extension=ext,
            remote_path=remote_path,
            local_path=dest_path,
            bytes_downloaded=bytes_downloaded,
            verified=verified,
            checksum_algorithm=matched_algo,
        )
    finally:
        if tmp_path is not None and tmp_path.exists():
            tmp_path.unlink(missing_ok=True)


def download_artifacts(
    gav: GAV,
    client: MavenClient,
    *,
    output_dir: Path,
    download_base_url: str | None = None,
    bare: bool = False,
    download_all: bool = False,
    extensions: Sequence[str] = (),
    include_pom: bool = False,
    include_sources: bool = False,
    include_javadoc: bool = False,
    verify: bool = True,
    show_progress: bool = False,
    console: Console | None = None,
) -> list[DownloadResult]:
    """Resolve and download one or more artifacts for a GAV coordinate."""
    effective_verify = False if bare else verify
    exts = resolve_extensions(
        gav,
        client,
        bare=bare,
        download_all=download_all,
        extensions=extensions,
        include_pom=include_pom,
        include_sources=include_sources,
        include_javadoc=include_javadoc,
    )

    output_dir.mkdir(parents=True, exist_ok=True)
    results: list[DownloadResult] = []

    if show_progress:
        err_console = console if console is not None else Console(stderr=True)
        with Progress(
            TextColumn("[bold blue]{task.description}"),
            BarColumn(),
            DownloadColumn(),
            TransferSpeedColumn(),
            TimeRemainingColumn(),
            console=err_console,
            transient=False,
        ) as progress:
            for ext in exts:
                results.append(
                    _download_single(
                        client,
                        gav,
                        ext,
                        output_dir,
                        download_base_url=download_base_url,
                        verify=effective_verify,
                        progress=progress,
                    )
                )
    else:
        for ext in exts:
            results.append(
                _download_single(
                    client,
                    gav,
                    ext,
                    output_dir,
                    download_base_url=download_base_url,
                    verify=effective_verify,
                    progress=None,
                )
            )

    return results
