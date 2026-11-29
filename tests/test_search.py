import math
import json
import xml.etree.ElementTree as ET
from urllib.parse import parse_qs, urlparse

import pytest
import responses

from conftest import SEARCH_ENDPOINT, doc, json_page, xml_page
from maven_client.http import MavenClientError, make_session
from maven_client.search import (
    SearchClient,
    build_query,
    infer_core,
    parse_page,
    search,
)

DOCS = [doc("g", "a", f"1.{i}") for i in range(7)]


def client() -> SearchClient:
    return SearchClient(make_session(), "https://central.sonatype.com/")


def params_of(request) -> dict[str, str]:
    return {k: v[0] for k, v in parse_qs(urlparse(request.url).query, keep_blank_values=True).items()}


def serve(mocked, semantics: str, fmt: str = "json", docs=DOCS):
    """Register a fake search endpoint with page-index or row-offset 'start' semantics."""

    def callback(request):
        p = params_of(request)
        rows, start = int(p["rows"]), int(p["start"])
        lo = start * rows if semantics == "page" else start
        chunk = docs[lo : lo + rows]
        body = xml_page(chunk, len(docs), start) if fmt == "xml" else json_page(chunk, len(docs), start)
        return 200, {}, body

    mocked.add_callback(responses.GET, SEARCH_ENDPOINT, callback=callback)


# ---------------------------------------------------------------- query building


def test_build_query_joins_components():
    assert build_query("guice", ["g:x", "p:jar"]) == "guice AND g:x AND p:jar"
    assert build_query(None, ["g:x"]) == "g:x"


def test_build_query_requires_something():
    with pytest.raises(ValueError):
        build_query(None, [])
    with pytest.raises(ValueError):
        build_query("", ["  "])


@pytest.mark.parametrize(
    "query,core",
    [
        ("g:com.google.inject AND a:guice", "gav"),
        ("(g:x AND a:y)", "gav"),
        ("g:x AND a:y AND v:1.0", None),
        ("g:x", None),
        ("guice", None),
        ("1:abc", None),
    ],
)
def test_infer_core(query, core):
    assert infer_core(query) == core


def test_fetch_page_params(mocked):
    mocked.get(SEARCH_ENDPOINT, body=json_page(DOCS[:2]))
    client().fetch_page("g:x AND a:y", rows=2, start=3, wt="json", core="gav")
    client().fetch_page("guice", rows=2, start=0)
    first, second = (params_of(c.request) for c in mocked.calls)
    assert first == {"q": "g:x AND a:y", "rows": "2", "start": "3", "wt": "json", "core": "gav"}
    assert "core" not in second


# ---------------------------------------------------------------- pagination


@pytest.mark.parametrize("semantics", ["page", "offset"])
@pytest.mark.parametrize("rows", [1, 2, 3, 7, 10])
def test_all_pages_auto_detects(mocked, semantics, rows):
    serve(mocked, semantics)
    result = search(client(), "g:g", rows=rows, all_pages=True)
    assert [d["v"] for d in result.docs] == [d["v"] for d in DOCS]
    # Dedupe would hide a wrong guess on an offset server (it just re-fetches overlapping
    # rows), so also check that detection keeps the number of requests near-optimal.
    assert len(mocked.calls) <= math.ceil(len(DOCS) / rows) + 1


@pytest.mark.parametrize("semantics", ["page", "offset"])
def test_all_pages_explicit_mode(mocked, semantics):
    serve(mocked, semantics)
    result = search(client(), "g:g", rows=3, all_pages=True, page_mode=semantics)
    assert len(result.docs) == 7
    assert result.mode == semantics


def test_auto_detection_result(mocked):
    serve(mocked, "page")
    assert search(client(), "q", rows=3, all_pages=True).mode == "page"


def test_auto_detection_offset_result(mocked):
    serve(mocked, "offset")
    assert search(client(), "q", rows=3, all_pages=True).mode == "offset"


def test_single_page_without_all_pages(mocked):
    serve(mocked, "page")
    result = search(client(), "q", rows=3)
    assert len(mocked.calls) == 1
    assert len(result.docs) == 3
    assert result.num_found == 7


def test_stops_when_page_adds_nothing(mocked):
    # A broken server that always returns the same page must not loop forever.
    mocked.get(SEARCH_ENDPOINT, body=json_page(DOCS[:3], num_found=100))
    result = search(client(), "q", rows=3, all_pages=True, page_mode="page")
    assert len(result.docs) == 3
    assert len(mocked.calls) == 2


def test_progress_callback(mocked):
    serve(mocked, "page")
    seen = []
    search(client(), "q", rows=3, all_pages=True, on_page=lambda r: seen.append(len(r.docs)))
    assert seen == [3, 6, 7]


# ---------------------------------------------------------------- output


def test_single_page_output_is_raw(mocked):
    body = json_page(DOCS[:2])
    mocked.get(SEARCH_ENDPOINT, body=body)
    assert search(client(), "q", rows=2).to_bytes() == body.encode()


def test_merged_json_output(mocked):
    serve(mocked, "page")
    data = json.loads(search(client(), "q", rows=3, all_pages=True).to_bytes())
    assert [d["v"] for d in data["response"]["docs"]] == [d["v"] for d in DOCS]
    assert data["response"]["numFound"] == 7


def test_merged_xml_output(mocked):
    serve(mocked, "page", fmt="xml")
    result = search(client(), "q", rows=3, all_pages=True, wt="xml")
    assert [d["v"] for d in result.docs] == [d["v"] for d in DOCS]
    root = ET.fromstring(result.to_bytes())
    assert [e.findtext("v") for e in root.find("response/docs")] == [d["v"] for d in DOCS]


def test_parse_standard_solr_xml():
    raw = (
        b'<response><lst name="responseHeader"><int name="status">0</int></lst>'
        b'<result name="response" numFound="2" start="0">'
        b'<doc><str name="id">g:a:1</str><str name="g">g</str><arr name="ec"><str>.jar</str></arr></doc>'
        b'<doc><str name="id">g:a:2</str></doc></result></response>'
    )
    page = parse_page(raw, "xml", 0)
    assert page.num_found == 2
    assert page.docs[0] == {"id": "g:a:1", "g": "g", "ec": [".jar"]}


# ---------------------------------------------------------------- errors


def test_http_error(mocked):
    mocked.get(SEARCH_ENDPOINT, status=404)
    with pytest.raises(MavenClientError, match="HTTP 404"):
        client().fetch_page("q")


def test_api_error_status(mocked):
    mocked.get(SEARCH_ENDPOINT, json={"responseHeader": {"status": 400}, "response": {}})
    with pytest.raises(MavenClientError, match="status 400"):
        client().fetch_page("q")


def test_garbage_response(mocked):
    mocked.get(SEARCH_ENDPOINT, body="<html>nope</html>")
    with pytest.raises(MavenClientError, match="JSON"):
        client().fetch_page("q")
