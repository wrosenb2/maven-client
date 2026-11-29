"""Identify JAR coordinates via embedded pom.properties and Maven Central SHA-1 lookup."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
import hashlib
from pathlib import Path
from typing import Any
import zipfile

from maven_client.api import AmbiguousMatchError, MavenClient
from maven_client.coordinates import GAV

_CHUNK_SIZE = 65536


@dataclass(slots=True)
class IdentifyResult:
    """Identification outcome for a single JAR file."""

    file: Path
    sha1: str
    found: bool
    method: str | None = None
    gav: GAV | None = None
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "file": str(self.file),
            "sha1": self.sha1,
            "found": self.found,
            "method": self.method,
            "group_id": self.gav.group_id if self.gav else None,
            "artifact_id": self.gav.artifact_id if self.gav else None,
            "version": self.gav.version if self.gav else None,
            "gav": self.gav.coordinates if self.gav else None,
            "warnings": list(self.warnings),
        }


def _unescape_property_token(raw: str) -> str:
    out: list[str] = []
    i = 0
    n = len(raw)
    while i < n:
        ch = raw[i]
        if ch == "\\" and i + 1 < n:
            nxt = raw[i + 1]
            if nxt == "t":
                out.append("\t")
                i += 2
            elif nxt == "n":
                out.append("\n")
                i += 2
            elif nxt == "r":
                out.append("\r")
                i += 2
            elif nxt == "f":
                out.append("\f")
                i += 2
            elif nxt == "u" and i + 6 <= n:
                hex_part = raw[i + 2 : i + 6]
                try:
                    out.append(chr(int(hex_part, 16)))
                    i += 6
                    continue
                except ValueError:
                    out.append(nxt)
                    i += 2
            else:
                out.append(nxt)
                i += 2
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def _ends_with_odd_backslashes(line: str) -> bool:
    count = 0
    idx = len(line) - 1
    while idx >= 0 and line[idx] == "\\":
        count += 1
        idx -= 1
    return (count % 2) == 1


def parse_java_properties(text: str) -> dict[str, str]:
    """Parse a Java .properties file into a key-value dictionary."""
    logical_lines: list[str] = []
    buffer = ""
    continuing = False

    for raw_line in text.splitlines():
        if continuing:
            stripped = raw_line.lstrip(" \t\f")
            buffer += stripped
        else:
            stripped = raw_line.lstrip(" \t\f")
            if not stripped or stripped[0] in ("#", "!"):
                continue
            buffer = stripped

        if _ends_with_odd_backslashes(buffer):
            buffer = buffer[:-1]
            continuing = True
        else:
            logical_lines.append(buffer)
            buffer = ""
            continuing = False

    if continuing and buffer:
        logical_lines.append(buffer)

    props: dict[str, str] = {}
    for line in logical_lines:
        # Find separator: unescaped '=', ':', or whitespace
        key_end = len(line)
        i = 0
        while i < len(line):
            ch = line[i]
            if ch == "\\":
                i += 2
                continue
            if ch in ("=", ":", " ", "\t", "\f"):
                key_end = i
                break
            i += 1

        raw_key = line[:key_end]
        val_start = key_end
        while val_start < len(line) and line[val_start] in (" ", "\t", "\f"):
            val_start += 1
        if val_start < len(line) and line[val_start] in ("=", ":"):
            val_start += 1
            while val_start < len(line) and line[val_start] in (" ", "\t", "\f"):
                val_start += 1

        key = _unescape_property_token(raw_key)
        value = _unescape_property_token(line[val_start:])
        if key:
            props[key] = value
    return props


def compute_sha1(path: Path) -> str:
    """Compute the lowercase SHA-1 hex digest of a file."""
    hasher = hashlib.sha1()
    with path.open("rb") as fh:
        while chunk := fh.read(_CHUNK_SIZE):
            hasher.update(chunk)
    return hasher.hexdigest().lower()


def find_valid_pom_properties(jar_path: Path) -> list[GAV]:
    """Return all GAVs from valid META-INF/maven/<g>/<a>/pom.properties entries in a JAR."""
    candidates: list[GAV] = []
    with zipfile.ZipFile(jar_path, "r") as zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            parts = info.filename.split("/")
            if (
                len(parts) != 5
                or parts[0] != "META-INF"
                or parts[1] != "maven"
                or parts[4] != "pom.properties"
            ):
                continue
            path_group, path_artifact = parts[2], parts[3]
            if not path_group or not path_artifact:
                continue

            raw_bytes = zf.read(info)
            try:
                text = raw_bytes.decode("utf-8")
            except UnicodeDecodeError:
                text = raw_bytes.decode("latin-1")

            props = parse_java_properties(text)
            prop_group = props.get("groupId", "").strip()
            prop_artifact = props.get("artifactId", "").strip()
            prop_version = props.get("version", "").strip()

            if (
                prop_group == path_group
                and prop_artifact == path_artifact
                and prop_version
            ):
                candidates.append(
                    GAV(
                        group_id=prop_group,
                        artifact_id=prop_artifact,
                        version=prop_version,
                    )
                )
    return candidates


def identify_jar(
    jar_path: Path,
    client: MavenClient,
    *,
    warn: Callable[[str], None] | None = None,
) -> IdentifyResult:
    """Identify a JAR using pom.properties first, then Maven Central SHA-1 lookup."""
    sha1 = compute_sha1(jar_path)
    warnings: list[str] = []

    def emit_warning(msg: str) -> None:
        warnings.append(msg)
        if warn is not None:
            warn(msg)

    # Step 1: Inspect META-INF/maven/<groupId>/<artifactId>/pom.properties
    try:
        candidates = find_valid_pom_properties(jar_path)
    except zipfile.BadZipFile:
        emit_warning(f"{jar_path}: file is not a valid ZIP/JAR archive; skipping pom.properties.")
        candidates = []

    if len(candidates) == 1:
        return IdentifyResult(
            file=jar_path,
            sha1=sha1,
            found=True,
            method="pom.properties",
            gav=candidates[0],
            warnings=warnings,
        )
    if len(candidates) > 1:
        filename = jar_path.name
        matched = [
            cand
            for cand in candidates
            if f"{cand.artifact_id}-{cand.version}.jar" == filename
        ]
        if len(matched) == 1:
            return IdentifyResult(
                file=jar_path,
                sha1=sha1,
                found=True,
                method="pom.properties",
                gav=matched[0],
                warnings=warnings,
            )
        cand_list = ", ".join(str(c) for c in candidates)
        emit_warning(
            f"{jar_path}: multiple valid pom.properties entries found ({cand_list}) "
            f"and filename {filename!r} did not uniquely disambiguate them."
        )

    # Step 2: Query Maven Central by SHA-1 digest
    docs = client.lookup_sha1(sha1)
    if len(docs) > 1:
        coords = ", ".join(
            f"{d.get('g', '?')}:{d.get('a', '?')}:{d.get('v', d.get('latestVersion', '?'))}"
            for d in docs
        )
        raise AmbiguousMatchError(
            f"Multiple Maven Central matches ({len(docs)}) found for {jar_path} "
            f"(SHA-1 {sha1}): {coords}"
        )

    if len(docs) == 1:
        doc = docs[0]
        group_id = str(doc.get("g", "")).strip()
        artifact_id = str(doc.get("a", "")).strip()
        version = str(doc.get("v") or doc.get("latestVersion") or "").strip()
        if group_id and artifact_id and version:
            return IdentifyResult(
                file=jar_path,
                sha1=sha1,
                found=True,
                method="sha1",
                gav=GAV(group_id=group_id, artifact_id=artifact_id, version=version),
                warnings=warnings,
            )

    return IdentifyResult(
        file=jar_path,
        sha1=sha1,
        found=False,
        method=None,
        gav=None,
        warnings=warnings,
    )
