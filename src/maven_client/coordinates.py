"""Maven coordinate parsing, repository path helpers, and query inspection."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
import re

_FIELD_G_RE = re.compile(r"(?:^|[\s(+!-])g:\S")
_FIELD_A_RE = re.compile(r"(?:^|[\s(+!-])a:\S")
_FIELD_V_RE = re.compile(r"(?:^|[\s(+!-])v:\S")


def normalize_extension(ext: str) -> str:
    """Normalize an artifact extension/classifier suffix (e.g. 'pom' -> '.pom', '-sources.jar' unchanged)."""
    cleaned = ext.strip()
    if not cleaned:
        raise ValueError("Artifact extension must not be empty.")
    if "/" in cleaned or "\\" in cleaned or ".." in cleaned:
        raise ValueError(f"Invalid artifact extension: {ext!r}")
    if cleaned.startswith((".", "-")):
        return cleaned
    return f".{cleaned}"


@dataclass(frozen=True, slots=True)
class GAV:
    """Maven artifact coordinates (groupId:artifactId:version)."""

    group_id: str
    artifact_id: str
    version: str

    @classmethod
    def parse(cls, raw: str) -> GAV:
        """Parse a 'groupId:artifactId:version' coordinate string."""
        parts = raw.split(":")
        if len(parts) != 3:
            raise ValueError(
                f"Invalid GAV coordinates {raw!r}: expected 'groupId:artifactId:version'."
            )
        group_id, artifact_id, version = (part.strip() for part in parts)
        if not group_id or not artifact_id or not version:
            raise ValueError(
                f"Invalid GAV coordinates {raw!r}: groupId, artifactId, and version must be non-empty."
            )
        for label, value in (
            ("groupId", group_id),
            ("artifactId", artifact_id),
            ("version", version),
        ):
            if "/" in value or "\\" in value or ".." in value:
                raise ValueError(f"Invalid {label} in coordinates {raw!r}: {value!r}")
        return cls(group_id=group_id, artifact_id=artifact_id, version=version)

    @property
    def coordinates(self) -> str:
        """Return canonical 'g:a:v' string."""
        return f"{self.group_id}:{self.artifact_id}:{self.version}"

    @property
    def repo_dir(self) -> str:
        """Return Maven 2 repository relative directory path."""
        group_path = self.group_id.replace(".", "/")
        return f"{group_path}/{self.artifact_id}/{self.version}"

    def artifact_filename(self, ext: str = ".jar") -> str:
        """Return filename for a given extension or classifier+extension (e.g. '.jar', '-sources.jar')."""
        normalized = normalize_extension(ext)
        return f"{self.artifact_id}-{self.version}{normalized}"

    def artifact_path(self, ext: str = ".jar") -> str:
        """Return Maven 2 repository relative file path for the given extension."""
        return f"{self.repo_dir}/{self.artifact_filename(ext)}"

    def __str__(self) -> str:
        return self.coordinates


def join_query_parts(parts: Sequence[str]) -> str:
    """Join one or more query components using ' AND '."""
    cleaned = [part.strip() for part in parts if part and part.strip()]
    if not cleaned:
        raise ValueError("At least one query component is required.")
    return " AND ".join(cleaned)


def should_default_core_gav(query: str) -> bool:
    """Return True when the query includes group ('g:') and artifact ('a:') but not version ('v:')."""
    return bool(
        _FIELD_G_RE.search(query)
        and _FIELD_A_RE.search(query)
        and not _FIELD_V_RE.search(query)
    )
