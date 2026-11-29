"""Client for the Maven Central Solr search API (``/solrsearch/select``)."""

from __future__ import annotations

import copy
import json
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Literal

import requests

from maven_client.http import MavenClientError, describe_error

PageMode = Literal["auto", "page", "offset"]

# A query field is a word followed by ':' at the start, after whitespace, '(' or '+'.
_FIELD_RE = re.compile(r"(?:^|[\s(+])([A-Za-z0-9_]+):")


def build_query(query: str | None, components: Iterable[str]) -> str:
    """Join the positional query and ``-q`` components with ``" AND "``."""
    parts = [p for p in ([query] if query else []) + list(components) if p and p.strip()]
    if not parts:
        raise ValueError("no query given; pass QUERY or at least one -q/--query")
    return " AND ".join(parts)


def query_fields(query: str) -> set[str]:
    return set(_FIELD_RE.findall(query))


def infer_core(query: str) -> str | None:
    """``gav`` if the query names a group and artifact but no version."""
    fields = query_fields(query)
    if {"g", "a"} <= fields and "v" not in fields:
        return "gav"
    return None


def search_endpoint(base_url: str) -> str:
    return base_url.rstrip("/") + "/solrsearch/select"


@dataclass
class Page:
    """One API response, parsed."""

    wt: str
    raw: bytes
    start: int
    num_found: int
    docs: list[dict[str, Any]]
    # The format-native objects for each doc (JSON dicts or XML elements), same order as docs.
    nodes: list[Any]
    # The parsed document: a dict for JSON, the root Element for XML.
    document: Any = None
    # For XML: the element that directly contains the doc nodes.
    container: Any = None


def doc_key(doc: dict[str, Any]) -> str:
    if doc.get("id"):
        return str(doc["id"])
    return json.dumps(doc, sort_keys=True, default=str)


def _parse_json(raw: bytes) -> tuple[Any, int, list[dict], list[Any], Any]:
    try:
        data = json.loads(raw)
    except ValueError as exc:
        raise MavenClientError(f"could not parse JSON response: {exc}") from exc
    if not isinstance(data, dict) or "response" not in data:
        raise MavenClientError("unexpected JSON response: missing 'response'")
    status = (data.get("responseHeader") or {}).get("status", 0)
    if status not in (0, "0"):
        raise MavenClientError(f"search API returned status {status}")
    response = data["response"]
    docs = list(response.get("docs") or [])
    return data, int(response.get("numFound", len(docs))), docs, docs, None


def _xml_value(elem: ET.Element) -> Any:
    children = list(elem)
    if children:
        return [_xml_value(c) for c in children]
    return elem.text if elem.text is not None else ""


def _parse_xml(raw: bytes) -> tuple[Any, int, list[dict], list[Any], Any]:
    try:
        root = ET.fromstring(raw)
    except ET.ParseError as exc:
        raise MavenClientError(f"could not parse XML response: {exc}") from exc

    status = root.findtext("responseHeader/status")
    if status is None:  # Standard Solr XML: <lst name="responseHeader"><int name="status">
        status = root.findtext("lst[@name='responseHeader']/int[@name='status']")
    if status not in (None, "0"):
        raise MavenClientError(f"search API returned status {status}")

    # central.sonatype.com: <response><numFound/><docs><docs>..</docs></docs></response>
    response = root.find("response")
    if response is not None and response.find("docs") is not None:
        container = response.find("docs")
        nodes = list(container)
        docs = [{c.tag: _xml_value(c) for c in node} for node in nodes]
        num_found = int(response.findtext("numFound") or len(docs))
        return root, num_found, docs, nodes, container

    # Standard Solr XML: <response><result numFound=".."><doc><str name="id">..</str></doc></result>
    result = root.find("result")
    if result is not None:
        nodes = result.findall("doc")
        docs = [{c.get("name", c.tag): _xml_value(c) for c in node} for node in nodes]
        num_found = int(result.get("numFound", len(docs)))
        return root, num_found, docs, nodes, result

    raise MavenClientError("unexpected XML response: no documents element found")


def parse_page(raw: bytes, wt: str, start: int) -> Page:
    parser = _parse_xml if wt == "xml" else _parse_json
    document, num_found, docs, nodes, container = parser(raw)
    return Page(wt, raw, start, num_found, docs, nodes, document, container)


class SearchClient:
    def __init__(self, session: requests.Session, base_url: str):
        self.session = session
        self.base_url = base_url
        self.endpoint = search_endpoint(base_url)

    def fetch_page(
        self,
        query: str,
        *,
        rows: int = 20,
        start: int = 0,
        wt: str = "json",
        core: str | None = None,
    ) -> Page:
        params: dict[str, Any] = {"q": query, "rows": rows, "start": start, "wt": wt}
        if core is not None:
            params["core"] = core
        try:
            resp = self.session.get(self.endpoint, params=params)
        except requests.RequestException as exc:
            raise MavenClientError(describe_error(exc)) from exc
        if not resp.ok:
            raise MavenClientError(f"search request failed: HTTP {resp.status_code} for {resp.url}")
        return parse_page(resp.content, wt, start)

    def find(self, query: str, rows: int = 20) -> Page:
        return self.fetch_page(query, rows=rows, start=0, wt="json")


@dataclass
class SearchResult:
    pages: list[Page]
    # (page index, doc index) of each unique doc, in order of first appearance.
    selected: list[tuple[int, int]] = field(default_factory=list)
    mode: str | None = None

    @property
    def num_found(self) -> int:
        return self.pages[0].num_found

    @property
    def docs(self) -> list[dict[str, Any]]:
        return [self.pages[p].docs[i] for p, i in self.selected]

    def to_bytes(self) -> bytes:
        """Serialize the (merged) response in the requested format."""
        first = self.pages[0]
        if len(self.pages) == 1:
            return first.raw
        nodes = [self.pages[p].nodes[i] for p, i in self.selected]
        if first.wt == "xml":
            root = copy.deepcopy(first.document)
            container = _find_container(root, first)
            for child in list(container):
                container.remove(child)
            container.extend(nodes)
            return ET.tostring(root, encoding="unicode").encode()
        data = copy.deepcopy(first.document)
        data["response"]["docs"] = nodes
        return json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode()


def _find_container(root: ET.Element, page: Page) -> ET.Element:
    # Locate the copy of page.container inside a deep-copied root.
    container = root.find("response/docs")
    if container is None:
        container = root.find("result")
    assert container is not None
    return container


ProgressCallback = Callable[[SearchResult], None]


def search(
    client: SearchClient,
    query: str,
    *,
    rows: int = 20,
    start: int = 0,
    wt: str = "json",
    core: str | None = None,
    all_pages: bool = False,
    page_mode: PageMode = "auto",
    on_page: ProgressCallback | None = None,
) -> SearchResult:
    """Run a search, optionally following pagination until results are exhausted.

    ``start`` is sent verbatim. Servers disagree on its meaning: central.sonatype.com
    treats it as a page index, classic Solr as a row offset. With ``page_mode="auto"``
    the second request uses ``start + 1`` and the overlap with the first page decides.
    """
    result = SearchResult(pages=[])
    seen: set[str] = set()

    def add(page: Page) -> int:
        idx = len(result.pages)
        result.pages.append(page)
        new = 0
        for i, doc in enumerate(page.docs):
            key = doc_key(doc)
            if key not in seen:
                seen.add(key)
                result.selected.append((idx, i))
                new += 1
        if on_page:
            on_page(result)
        return new

    def fetch(s: int) -> Page:
        return client.fetch_page(query, rows=rows, start=s, wt=wt, core=core)

    page = fetch(start)
    add(page)
    if not all_pages:
        return result

    mode: str = page_mode
    if mode == "auto" and rows == 1:
        mode = "page"  # both interpretations coincide
    current = start
    while page.docs and len(page.docs) >= rows and len(result.selected) < result.num_found:
        if mode == "offset":
            current = start + len(result.selected)
        else:  # "page", or "auto" probing with start + 1
            current += 1
        prev = page
        page = fetch(current)
        if mode == "auto":
            prev_keys = [doc_key(d) for d in prev.docs]
            keys = [doc_key(d) for d in page.docs]
            mode = "offset" if keys and keys[: len(prev_keys) - 1] == prev_keys[1:] else "page"
        if add(page) == 0:
            break
    result.mode = mode
    return result
