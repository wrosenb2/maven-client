import json
import re
import sys
from datetime import UTC, datetime, timedelta
from urllib.parse import urlsplit
from xml.etree import ElementTree

import click
from rich.console import Console
from rich.progress import Progress, SpinnerColumn, TextColumn

from .http import endpoint, get
from .output import PrettyCommand, output_options, output_settings, show_table, write_output

SEARCH_URL = "https://central.sonatype.com/"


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


@click.command(cls=PrettyCommand)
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
