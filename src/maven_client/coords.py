"""Maven coordinates and repository path helpers."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Coordinates:
    group_id: str
    artifact_id: str
    version: str
    extension: str | None = None
    classifier: str | None = None

    def __str__(self) -> str:
        parts = [self.group_id, self.artifact_id]
        if self.extension is not None:
            parts.append(self.extension)
            if self.classifier is not None:
                parts.append(self.classifier)
        parts.append(self.version)
        return ":".join(parts)

    @property
    def gav(self) -> str:
        return f"{self.group_id}:{self.artifact_id}:{self.version}"

    @property
    def base_name(self) -> str:
        """File name prefix shared by every artifact of this version."""
        return f"{self.artifact_id}-{self.version}"

    def dir_path(self) -> str:
        """Repository directory for this version, e.g. ``com/google/inject/guice/5.1.0``."""
        return "/".join([*self.group_id.split("."), self.artifact_id, self.version])

    def file_name(self, extension: str, classifier: str | None = None) -> str:
        suffix = f"-{classifier}" if classifier else ""
        return f"{self.base_name}{suffix}.{extension}"

    def file_path(self, file_name: str) -> str:
        return f"{self.dir_path()}/{file_name}"


def parse_gav(text: str) -> Coordinates:
    """Parse ``g:a:v``, ``g:a:ext:v`` or ``g:a:ext:classifier:v``."""
    parts = text.strip().split(":")
    if len(parts) not in (3, 4, 5) or not all(p.strip() for p in parts):
        raise ValueError(
            f"invalid coordinates {text!r}; expected groupId:artifactId[:extension[:classifier]]:version"
        )
    parts = [p.strip() for p in parts]
    if any("/" in p or p in (".", "..") for p in parts):
        raise ValueError(f"invalid coordinates {text!r}; components may not contain '/'")
    group_id, artifact_id, *middle, version = parts
    extension = middle[0] if len(middle) >= 1 else None
    classifier = middle[1] if len(middle) == 2 else None
    return Coordinates(group_id, artifact_id, version, extension, classifier)


def is_repo_layout(base_url: str) -> bool:
    """True if ``base_url`` is a plain repository root (as opposed to e.g. ``remotecontent?filepath=``)."""
    return "?" not in base_url


def artifact_url(base_url: str, path: str) -> str:
    """Join a repository base URL with a repository path.

    Query-style bases such as ``https://host/remotecontent?filepath=`` get the path
    appended verbatim; plain repository roots are joined with a single ``/``.
    """
    if not is_repo_layout(base_url):
        return base_url + path
    return base_url.rstrip("/") + "/" + path.lstrip("/")
