import hashlib
import json
import re
import zipfile
from pathlib import Path

import click

from .output import PrettyCommand, output_options, output_settings, show_table, write_output
from .search import SEARCH_URL, results, search_api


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


@click.command(cls=PrettyCommand)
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
