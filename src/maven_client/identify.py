"""Identify the Maven coordinates of jar files."""

from __future__ import annotations

import hashlib
import re
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from maven_client.http import MavenClientError
from maven_client.search import SearchClient

POM_PROPERTIES_RE = re.compile(r"^META-INF/maven/([^/]+)/([^/]+)/pom\.properties$")

Warn = Callable[[str], None]


@dataclass(frozen=True)
class Candidate:
    group_id: str
    artifact_id: str
    version: str
    entry: str

    @property
    def coordinates(self) -> str:
        return f"{self.group_id}:{self.artifact_id}:{self.version}"


@dataclass
class IdentifyResult:
    path: str
    status: str  # identified | not_found | error
    sha1: str | None = None
    method: str | None = None  # pom.properties | sha1
    group_id: str | None = None
    artifact_id: str | None = None
    version: str | None = None
    packaging: str | None = None
    message: str | None = None
    candidates: list[str] = field(default_factory=list)

    @property
    def coordinates(self) -> str | None:
        if self.group_id and self.artifact_id and self.version:
            return f"{self.group_id}:{self.artifact_id}:{self.version}"
        return None

    def to_json(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "sha1": self.sha1,
            "status": self.status,
            "method": self.method,
            "groupId": self.group_id,
            "artifactId": self.artifact_id,
            "version": self.version,
            "packaging": self.packaging,
            "coordinates": self.coordinates,
            "message": self.message,
            "candidates": self.candidates,
        }


def parse_properties(text: str) -> dict[str, str]:
    """Minimal Java ``.properties`` parser (enough for Maven's pom.properties)."""
    props: dict[str, str] = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line[0] in "#!":
            continue
        match = re.match(r"^((?:[^\\=:\s]|\\.)+)\s*[=:\s]\s*(.*)$", line)
        if match:
            key, value = match.groups()
        else:
            key, value = line, ""
        props[_unescape(key)] = _unescape(value.strip())
    return props


def _unescape(value: str) -> str:
    return re.sub(r"\\(.)", lambda m: m.group(1), value)


def pom_candidates(zf: zipfile.ZipFile) -> list[Candidate]:
    """pom.properties files at valid locations whose contents agree with their path."""
    candidates = []
    for entry in zf.namelist():
        match = POM_PROPERTIES_RE.match(entry)
        if not match:
            continue
        try:
            props = parse_properties(zf.read(entry).decode("utf-8", errors="replace"))
        except (KeyError, zipfile.BadZipFile, OSError):
            continue
        group_id, artifact_id = match.groups()
        version = props.get("version", "")
        if props.get("groupId") == group_id and props.get("artifactId") == artifact_id and version:
            candidates.append(Candidate(group_id, artifact_id, version, entry))
    return candidates


def choose_candidate(candidates: list[Candidate], file_name: str) -> Candidate | None:
    """Pick the single candidate, or the one whose ``<artifactId>-<version>.jar`` matches."""
    if len(candidates) == 1:
        return candidates[0]
    matching = [c for c in candidates if f"{c.artifact_id}-{c.version}.jar" == file_name]
    return matching[0] if len(matching) == 1 else None


def sha1_file(path: Path) -> str:
    digest = hashlib.sha1()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def identify_jar(
    path: Path,
    search: SearchClient | None,
    warn: Warn = lambda _msg: None,
) -> IdentifyResult:
    result = IdentifyResult(path=str(path), status="not_found")
    try:
        result.sha1 = sha1_file(path)
        with zipfile.ZipFile(path) as zf:
            candidates = pom_candidates(zf)
    except zipfile.BadZipFile:
        result.status, result.message = "error", "not a valid jar (zip) file"
        return result
    except OSError as exc:
        result.status, result.message = "error", f"could not read file: {exc.strerror or exc}"
        return result

    # Step 1: embedded pom.properties.
    chosen = choose_candidate(candidates, path.name)
    if chosen:
        result.status, result.method = "identified", "pom.properties"
        result.group_id, result.artifact_id, result.version = (
            chosen.group_id,
            chosen.artifact_id,
            chosen.version,
        )
        return result
    if candidates:
        listed = ", ".join(c.coordinates for c in candidates)
        warn(f"{path}: {len(candidates)} ambiguous pom.properties candidates ({listed})")
        result.candidates = [c.coordinates for c in candidates]

    # Step 2: SHA-1 lookup on Maven Central.
    if search is None:
        result.message = "no usable pom.properties; SHA-1 lookup skipped (--offline)"
        return result
    try:
        page = search.find(f"1:{result.sha1}")
    except MavenClientError as exc:
        result.status, result.message = "error", f"SHA-1 lookup failed: {exc}"
        return result
    if page.num_found == 0 or not page.docs:
        result.message = "no usable pom.properties and SHA-1 not found on Maven Central"
        return result
    if page.num_found > 1:
        result.status = "error"
        result.message = f"{page.num_found} artifacts on Maven Central share this SHA-1"
        result.candidates = [str(d.get("id") or "") for d in page.docs]
        return result
    doc = page.docs[0]
    result.status, result.method = "identified", "sha1"
    result.group_id, result.artifact_id, result.version = doc.get("g"), doc.get("a"), doc.get("v")
    result.packaging = doc.get("p")
    result.candidates = []
    return result
