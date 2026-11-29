"""HTTP client for Maven Central's search and artifact download APIs."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import json
import re
from typing import Any
from urllib.parse import quote, urlparse
import xml.etree.ElementTree as ET

import requests

from maven_client.coordinates import GAV

DEFAULT_BASE_URL = "https://central.sonatype.com/"

_CHECKSUM_LENGTHS: dict[str, int] = {
    "md5": 32,
    "sha1": 40,
    "sha256": 64,
    "sha512": 128,
}
_HEX_RE = re.compile(r"^[0-9a-f]+$")


class MavenClientError(Exception):
    """Base error for maven-client operations."""


class ApiError(MavenClientError):
    """Raised when an HTTP or API response error occurs."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        url: str | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.url = url


class ArtifactNotFoundError(ApiError):
    """Raised when an artifact or coordinate cannot be found."""


class ChecksumMismatchError(MavenClientError):
    """Raised when a downloaded file fails checksum verification."""

    def __init__(
        self,
        filepath: str,
        algorithm: str,
        expected: str,
        actual: str,
    ) -> None:
        super().__init__(
            f"Checksum mismatch for {filepath} ({algorithm}): "
            f"expected {expected}, got {actual}"
        )
        self.filepath = filepath
        self.algorithm = algorithm
        self.expected = expected
        self.actual = actual


class AmbiguousMatchError(MavenClientError):
    """Raised when a SHA-1 lookup unexpectedly returns multiple Maven Central matches."""


@dataclass(slots=True)
class SearchResult:
    """Parsed and raw response from Maven Central's search API."""

    raw_text: str
    wt: str
    num_found: int
    start: int
    docs: list[dict[str, Any]]
    url: str


def _parse_solr_json(raw_text: str, *, url: str) -> tuple[int, int, list[dict[str, Any]]]:
    try:
        payload = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise ApiError(f"Invalid JSON response from {url}: {exc}", url=url) from exc

    if not isinstance(payload, dict) or "response" not in payload:
        raise ApiError(f"Unexpected JSON response structure from {url}", url=url)

    resp = payload["response"]
    if not isinstance(resp, dict):
        raise ApiError(f"Unexpected 'response' object in JSON from {url}", url=url)

    num_found = int(resp.get("numFound", 0))
    start = int(resp.get("start", 0))
    docs = resp.get("docs", [])
    if not isinstance(docs, list):
        raise ApiError(f"Unexpected 'docs' field in JSON from {url}", url=url)
    return num_found, start, docs


def _parse_xml_value(elem: ET.Element) -> Any:
    tag = elem.tag
    text = elem.text or ""
    if tag == "str":
        return text
    if tag in ("int", "long"):
        try:
            return int(text)
        except ValueError:
            return text
    if tag in ("float", "double"):
        try:
            return float(text)
        except ValueError:
            return text
    if tag == "bool":
        return text.lower() == "true"
    if tag == "arr":
        return [_parse_xml_value(child) for child in elem]
    return text


def _parse_wrapped_xml_doc(doc_elem: ET.Element) -> dict[str, Any]:
    doc: dict[str, Any] = {}
    for field in doc_elem:
        children = list(field)
        if children:
            doc[field.tag] = [(child.text or "") for child in children]
            continue
        text = field.text or ""
        if not text:
            continue
        if field.tag in ("timestamp", "versionCount"):
            try:
                doc[field.tag] = int(text)
            except ValueError:
                doc[field.tag] = text
        else:
            doc[field.tag] = text
    return doc


def _parse_solr_xml(raw_text: str, *, url: str) -> tuple[int, int, list[dict[str, Any]]]:
    try:
        root = ET.fromstring(raw_text)
    except ET.ParseError as exc:
        raise ApiError(f"Invalid XML response from {url}: {exc}", url=url) from exc

    # Classic Apache Solr XML: <response><result name="response" numFound="..." start="..."><doc>...
    result_elem = root.find("./result[@name='response']")
    if result_elem is None:
        result_elem = root.find("./result")
    if result_elem is not None:
        num_found = int(result_elem.attrib.get("numFound", "0"))
        start = int(result_elem.attrib.get("start", "0"))
        docs: list[dict[str, Any]] = []
        for doc_elem in result_elem.findall("./doc"):
            doc: dict[str, Any] = {}
            for field in doc_elem:
                name = field.attrib.get("name")
                if name is not None:
                    doc[name] = _parse_xml_value(field)
            docs.append(doc)
        return num_found, start, docs

    # central.sonatype.com XML: <SolrWrappedResponse><response><numFound>...</numFound><docs><docs>...
    resp_elem = root.find("./response")
    if resp_elem is not None:
        num_found = int(resp_elem.findtext("./numFound") or "0")
        start = int(resp_elem.findtext("./start") or "0")
        docs_container = resp_elem.find("./docs")
        docs = []
        if docs_container is not None:
            for doc_elem in list(docs_container):
                docs.append(_parse_wrapped_xml_doc(doc_elem))
        return num_found, start, docs

    raise ApiError(f"Unexpected XML response structure from {url}", url=url)


def _merge_solr_json(
    first_raw: str,
    all_docs: list[dict[str, Any]],
    *,
    num_found: int,
    start: int,
) -> str:
    payload = json.loads(first_raw)
    resp = payload.setdefault("response", {})
    resp["numFound"] = num_found
    resp["start"] = start
    resp["docs"] = all_docs
    return json.dumps(payload, indent=2)


def _merge_solr_xml(
    pages: list[SearchResult],
    *,
    num_found: int,
    start: int,
) -> str:
    root = ET.fromstring(pages[0].raw_text)
    result_elem = root.find("./result[@name='response']")
    if result_elem is None:
        result_elem = root.find("./result")

    if result_elem is not None:
        for page in pages[1:]:
            page_root = ET.fromstring(page.raw_text)
            page_result = page_root.find("./result[@name='response']")
            if page_result is None:
                page_result = page_root.find("./result")
            if page_result is not None:
                for doc_elem in page_result.findall("./doc"):
                    result_elem.append(doc_elem)

        result_elem.set("numFound", str(num_found))
        result_elem.set("start", str(start))
        return ET.tostring(root, encoding="unicode", xml_declaration=True)

    resp_elem = root.find("./response")
    assert resp_elem is not None
    docs_container = resp_elem.find("./docs")
    if docs_container is None:
        docs_container = ET.SubElement(resp_elem, "docs")
    for page in pages[1:]:
        page_root = ET.fromstring(page.raw_text)
        page_docs = page_root.find("./response/docs")
        if page_docs is not None:
            for doc_elem in list(page_docs):
                docs_container.append(doc_elem)

    num_found_elem = resp_elem.find("./numFound")
    if num_found_elem is not None:
        num_found_elem.text = str(num_found)
    start_elem = resp_elem.find("./start")
    if start_elem is not None:
        start_elem.text = str(start)
    return ET.tostring(root, encoding="unicode", xml_declaration=True)


def parse_checksum_text(text: str, algorithm: str) -> str:
    """Extract and validate a hex digest from a Maven checksum file."""
    cleaned = text.strip()
    if not cleaned:
        raise ApiError(f"Empty {algorithm} checksum response.")

    first_line = cleaned.splitlines()[0].strip()
    if "=" in first_line:
        candidate = first_line.rsplit("=", 1)[-1].strip().split()[0].lower()
    else:
        candidate = first_line.split()[0].lower()

    expected_len = _CHECKSUM_LENGTHS.get(algorithm.lower())
    if not _HEX_RE.match(candidate) or (
        expected_len is not None and len(candidate) != expected_len
    ):
        raise ApiError(f"Invalid {algorithm} checksum content: {first_line!r}")
    return candidate


class MavenClient:
    """Client for interacting with Maven Central search and download endpoints."""

    def __init__(
        self,
        base_url: str = DEFAULT_BASE_URL,
        *,
        session: requests.Session | None = None,
        timeout: float = 30.0,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self._owns_session = session is None
        self.session = session if session is not None else requests.Session()
        if "User-Agent" not in self.session.headers:
            self.session.headers["User-Agent"] = "maven-client/0.1.0"

    def close(self) -> None:
        if self._owns_session:
            self.session.close()

    def __enter__(self) -> MavenClient:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    def build_search_url(self) -> str:
        """Build the Solr search select endpoint URL."""
        if self.base_url.endswith("/solrsearch/select"):
            return self.base_url
        return f"{self.base_url}/solrsearch/select"

    def build_download_url(
        self,
        filepath: str,
        *,
        download_base_url: str | None = None,
    ) -> str:
        """Build download URL using remotecontent (default) or a custom repository base URL."""
        clean_path = filepath.lstrip("/")
        encoded_path = quote(clean_path, safe="/")
        if download_base_url is None:
            base = self.base_url
            if base.endswith("/solrsearch/select"):
                base = base.removesuffix("/solrsearch/select")
            if base.endswith("/remotecontent"):
                return f"{base}?filepath={encoded_path}"
            return f"{base}/remotecontent?filepath={encoded_path}"

        custom = download_base_url.rstrip("/")
        if custom.endswith("/remotecontent"):
            return f"{custom}?filepath={encoded_path}"
        return f"{custom}/{encoded_path}"

    def search(
        self,
        query: str,
        *,
        wt: str = "json",
        core: str | None = None,
        rows: int = 20,
        start: int = 0,
    ) -> SearchResult:
        """Execute a search query against Maven Central's Solr REST API."""
        url = self.build_search_url()
        params: dict[str, str | int] = {
            "q": query,
            "wt": wt,
            "rows": rows,
            "start": start,
        }
        if core:
            params["core"] = core

        try:
            response = self.session.get(url, params=params, timeout=self.timeout)
        except requests.RequestException as exc:
            raise ApiError(f"Request to {url} failed: {exc}", url=url) from exc

        if response.status_code >= 400:
            raise ApiError(
                f"Search API returned HTTP {response.status_code} for {response.url}",
                status_code=response.status_code,
                url=response.url,
            )

        raw_text = response.text
        if wt == "json":
            num_found, resp_start, docs = _parse_solr_json(raw_text, url=response.url)
        elif wt == "xml":
            num_found, resp_start, docs = _parse_solr_xml(raw_text, url=response.url)
        else:
            raise ValueError(f"Unsupported response format wt={wt!r}")

        return SearchResult(
            raw_text=raw_text,
            wt=wt,
            num_found=num_found,
            start=resp_start,
            docs=docs,
            url=response.url,
        )

    def _uses_page_indexed_start(self, first_page: SearchResult) -> bool:
        """Detect endpoints (like central.sonatype.com) where `start` is a 0-based page index."""
        host = (urlparse(self.base_url).hostname or "").lower()
        if host == "central.sonatype.com":
            return True
        if first_page.wt == "xml" and "<SolrWrappedResponse" in first_page.raw_text:
            return True
        if first_page.wt == "json":
            try:
                payload = json.loads(first_page.raw_text)
                params = payload.get("responseHeader", {}).get("params", {})
                if isinstance(params, dict) and params.get("version") == "None":
                    return True
            except (json.JSONDecodeError, AttributeError):
                pass
        return False

    def search_all_pages(
        self,
        query: str,
        *,
        wt: str = "json",
        core: str | None = None,
        rows: int = 20,
        start: int = 0,
        on_page: Callable[[int, int, int], None] | None = None,
    ) -> SearchResult:
        """Paginate through search results starting at `start` until exhausted.

        Supports both classic Solr item-offset pagination (e.g. search.maven.org)
        and 0-based page-index pagination (central.sonatype.com).
        """
        if rows <= 0:
            raise ValueError("rows must be greater than 0 when fetching all pages.")

        first_page = self.search(
            query,
            wt=wt,
            core=core,
            rows=rows,
            start=start,
        )
        pages: list[SearchResult] = [first_page]
        all_docs: list[dict[str, Any]] = list(first_page.docs)
        num_found = first_page.num_found
        page_indexed = self._uses_page_indexed_start(first_page)
        page_num = 1

        def item_offset_base() -> int:
            return start * rows if page_indexed else start

        def remaining_total() -> int:
            return max(len(all_docs), num_found - item_offset_base())

        if on_page is not None:
            on_page(len(all_docs), remaining_total(), page_num)

        while first_page.docs and (item_offset_base() + len(all_docs)) < num_found:
            next_start = (start + page_num) if page_indexed else (start + len(all_docs))
            page = self.search(
                query,
                wt=wt,
                core=core,
                rows=rows,
                start=next_start,
            )

            # Adaptive check on page 2 in case server pagination semantics differ from heuristic
            if page_num == 1 and rows > 1:
                if (
                    page_indexed
                    and len(first_page.docs) > 1
                    and page.docs
                    and page.docs[0] == first_page.docs[1]
                ):
                    page_indexed = False
                    page = self.search(
                        query,
                        wt=wt,
                        core=core,
                        rows=rows,
                        start=start + len(all_docs),
                    )
                elif (
                    not page_indexed
                    and not page.docs
                    and (start + len(all_docs)) < num_found
                ):
                    probe = self.search(
                        query,
                        wt=wt,
                        core=core,
                        rows=rows,
                        start=start + 1,
                    )
                    if probe.docs and (
                        len(first_page.docs) <= 1
                        or probe.docs[0] != first_page.docs[1]
                    ):
                        page_indexed = True
                        page = probe

            page_num += 1
            num_found = page.num_found
            if not page.docs:
                if on_page is not None:
                    on_page(len(all_docs), len(all_docs), page_num)
                break

            pages.append(page)
            all_docs.extend(page.docs)
            if on_page is not None:
                on_page(len(all_docs), remaining_total(), page_num)

        if len(pages) == 1:
            return pages[0]

        if wt == "json":
            merged_raw = _merge_solr_json(
                pages[0].raw_text,
                all_docs,
                num_found=num_found,
                start=start,
            )
        elif wt == "xml":
            merged_raw = _merge_solr_xml(
                pages,
                num_found=num_found,
                start=start,
            )
        else:
            raise ValueError(f"Unsupported response format wt={wt!r}")

        return SearchResult(
            raw_text=merged_raw,
            wt=wt,
            num_found=num_found,
            start=start,
            docs=all_docs,
            url=pages[0].url,
        )

    def resolve_gav(self, gav: GAV) -> dict[str, Any]:
        """Resolve exact GAV metadata from Maven Central."""
        query = f'g:"{gav.group_id}" AND a:"{gav.artifact_id}" AND v:"{gav.version}"'
        result = self.search(query, wt="json", core="gav", rows=20, start=0)
        for doc in result.docs:
            if (
                doc.get("g") == gav.group_id
                and doc.get("a") == gav.artifact_id
                and doc.get("v") == gav.version
            ):
                return doc
        raise ArtifactNotFoundError(
            f"Artifact {gav} was not found on Maven Central.",
            status_code=404,
            url=result.url,
        )

    def lookup_sha1(self, sha1: str) -> list[dict[str, Any]]:
        """Query Maven Central by artifact SHA-1 digest."""
        result = self.search(f"1:{sha1}", wt="json", rows=20, start=0)
        return result.docs

    def stream_download(
        self,
        filepath: str,
        *,
        download_base_url: str | None = None,
    ) -> requests.Response:
        """Open a streaming HTTP GET response for an artifact file."""
        url = self.build_download_url(filepath, download_base_url=download_base_url)
        try:
            response = self.session.get(url, stream=True, timeout=self.timeout)
        except requests.RequestException as exc:
            raise ApiError(f"Download request to {url} failed: {exc}", url=url) from exc

        if response.status_code == 404:
            response.close()
            raise ArtifactNotFoundError(
                f"Remote file not found (HTTP 404): {url}",
                status_code=404,
                url=url,
            )
        if response.status_code >= 400:
            status = response.status_code
            response.close()
            raise ApiError(
                f"Download failed with HTTP {status}: {url}",
                status_code=status,
                url=url,
            )
        return response

    def fetch_checksum(
        self,
        filepath: str,
        algorithm: str,
        *,
        download_base_url: str | None = None,
    ) -> str | None:
        """Fetch a remote checksum file (e.g. .sha1, .sha256, .md5). Returns None on 404."""
        checksum_path = f"{filepath}.{algorithm}"
        url = self.build_download_url(
            checksum_path, download_base_url=download_base_url
        )
        try:
            response = self.session.get(url, timeout=self.timeout)
        except requests.RequestException as exc:
            raise ApiError(
                f"Checksum request to {url} failed: {exc}", url=url
            ) from exc

        if response.status_code == 404:
            return None
        if response.status_code >= 400:
            raise ApiError(
                f"Checksum fetch failed with HTTP {response.status_code}: {url}",
                status_code=response.status_code,
                url=url,
            )
        return parse_checksum_text(response.text, algorithm)
