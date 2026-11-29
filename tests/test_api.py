"""Tests for maven_client.api."""

from __future__ import annotations

import json
from unittest.mock import MagicMock

import pytest
import requests

from maven_client.api import (
    ApiError,
    ArtifactNotFoundError,
    MavenClient,
    parse_checksum_text,
)
from maven_client.coordinates import GAV

SAMPLE_JSON = json.dumps(
    {
        "responseHeader": {"status": 0},
        "response": {
            "numFound": 1,
            "start": 0,
            "docs": [
                {
                    "id": "com.google.inject:guice:5.1.0",
                    "g": "com.google.inject",
                    "a": "guice",
                    "v": "5.1.0",
                    "p": "jar",
                    "timestamp": 1640995200000,
                    "ec": [".jar", ".pom", "-sources.jar"],
                }
            ],
        },
    }
)

SAMPLE_XML = """<?xml version="1.0" encoding="UTF-8"?>
<response>
  <lst name="responseHeader"><int name="status">0</int></lst>
  <result name="response" numFound="1" start="0">
    <doc>
      <str name="g">com.google.inject</str>
      <str name="a">guice</str>
      <str name="latestVersion">5.1.0</str>
      <str name="p">jar</str>
      <long name="timestamp">1640995200000</long>
      <int name="versionCount">35</int>
      <arr name="ec"><str>.jar</str><str>.pom</str></arr>
    </doc>
  </result>
</response>
"""


def _mock_response(
    *,
    status_code: int = 200,
    text: str = "",
    url: str = "https://central.sonatype.com/solrsearch/select",
) -> MagicMock:
    resp = MagicMock(spec=requests.Response)
    resp.status_code = status_code
    resp.text = text
    resp.url = url
    return resp


def test_build_urls() -> None:
    client = MavenClient("https://central.sonatype.com/")
    assert client.build_search_url() == "https://central.sonatype.com/solrsearch/select"
    assert (
        client.build_download_url("com/google/guava/guava/33.0.0-jre/guava-33.0.0-jre.jar")
        == "https://central.sonatype.com/remotecontent?filepath=com/google/guava/guava/33.0.0-jre/guava-33.0.0-jre.jar"
    )
    assert (
        client.build_download_url(
            "com/google/guava/guava/33.0.0-jre/guava-33.0.0-jre.jar",
            download_base_url="https://repo1.maven.org/maven2/",
        )
        == "https://repo1.maven.org/maven2/com/google/guava/guava/33.0.0-jre/guava-33.0.0-jre.jar"
    )
    assert (
        client.build_download_url(
            "com/example/a/1.0/a-1.0.jar",
            download_base_url="https://search.maven.org/remotecontent",
        )
        == "https://search.maven.org/remotecontent?filepath=com/example/a/1.0/a-1.0.jar"
    )


def test_search_json() -> None:
    session = MagicMock(spec=requests.Session)
    session.headers = {}
    session.get.return_value = _mock_response(text=SAMPLE_JSON)

    client = MavenClient(session=session)
    res = client.search("g:com.google.inject AND a:guice", core="gav", rows=10, start=5)

    assert res.num_found == 1
    assert res.start == 0
    assert len(res.docs) == 1
    assert res.docs[0]["a"] == "guice"
    session.get.assert_called_once_with(
        "https://central.sonatype.com/solrsearch/select",
        params={
            "q": "g:com.google.inject AND a:guice",
            "wt": "json",
            "rows": 10,
            "start": 5,
            "core": "gav",
        },
        timeout=30.0,
    )


def test_search_xml() -> None:
    session = MagicMock(spec=requests.Session)
    session.headers = {}
    session.get.return_value = _mock_response(text=SAMPLE_XML)

    client = MavenClient(session=session)
    res = client.search("guice", wt="xml")

    assert res.wt == "xml"
    assert res.num_found == 1
    assert res.docs[0]["g"] == "com.google.inject"
    assert res.docs[0]["versionCount"] == 35
    assert res.docs[0]["ec"] == [".jar", ".pom"]
    # 'core' should not be in params when omitted
    _, kwargs = session.get.call_args
    assert "core" not in kwargs["params"]


def test_search_http_and_parse_errors() -> None:
    session = MagicMock(spec=requests.Session)
    session.headers = {}
    client = MavenClient(session=session)

    session.get.return_value = _mock_response(status_code=503, text="Service Unavailable")
    with pytest.raises(ApiError, match="HTTP 503"):
        client.search("guice")

    session.get.return_value = _mock_response(status_code=200, text="not-json")
    with pytest.raises(ApiError, match="Invalid JSON"):
        client.search("guice", wt="json")

    session.get.return_value = _mock_response(status_code=200, text="<broken")
    with pytest.raises(ApiError, match="Invalid XML"):
        client.search("guice", wt="xml")

    session.get.side_effect = requests.ConnectionError("boom")
    with pytest.raises(ApiError, match="boom"):
        client.search("guice")


def test_resolve_gav_found_and_missing() -> None:
    session = MagicMock(spec=requests.Session)
    session.headers = {}
    client = MavenClient(session=session)

    session.get.return_value = _mock_response(text=SAMPLE_JSON)
    doc = client.resolve_gav(GAV.parse("com.google.inject:guice:5.1.0"))
    assert doc["v"] == "5.1.0"

    with pytest.raises(ArtifactNotFoundError):
        client.resolve_gav(GAV.parse("com.google.inject:guice:9.9.9"))


def test_parse_checksum_text() -> None:
    sha1 = "a" * 40
    assert parse_checksum_text(f"  {sha1}  \n", "sha1") == sha1
    assert parse_checksum_text(f"{sha1.upper()}  guice-5.1.0.jar", "sha1") == sha1
    assert parse_checksum_text(f"SHA1(guice-5.1.0.jar)= {sha1}", "sha1") == sha1

    with pytest.raises(ApiError):
        parse_checksum_text("not-a-checksum", "sha1")
    with pytest.raises(ApiError):
        parse_checksum_text("", "sha1")


def test_fetch_checksum_404_returns_none() -> None:
    session = MagicMock(spec=requests.Session)
    session.headers = {}
    session.get.return_value = _mock_response(status_code=404)

    client = MavenClient(session=session)
    assert client.fetch_checksum("com/foo/bar/1.0/bar-1.0.jar", "sha256") is None


def test_search_all_pages_json_offset_based_search_maven_org() -> None:
    session = MagicMock(spec=requests.Session)
    session.headers = {}

    page1 = json.dumps(
        {
            "responseHeader": {"status": 0},
            "response": {
                "numFound": 5,
                "start": 1,
                "docs": [{"g": "com.a", "a": "x", "v": "2"}, {"g": "com.a", "a": "x", "v": "3"}],
            },
        }
    )
    page2 = json.dumps(
        {
            "responseHeader": {"status": 0},
            "response": {
                "numFound": 5,
                "start": 3,
                "docs": [{"g": "com.a", "a": "x", "v": "4"}, {"g": "com.a", "a": "x", "v": "5"}],
            },
        }
    )
    session.get.side_effect = [_mock_response(text=page1), _mock_response(text=page2)]

    progress_events: list[tuple[int, int, int]] = []
    client = MavenClient(base_url="https://search.maven.org/", session=session)
    res = client.search_all_pages(
        "g:com.a AND a:x",
        core="gav",
        rows=2,
        start=1,
        on_page=lambda fetched, total, page_num: progress_events.append(
            (fetched, total, page_num)
        ),
    )

    assert res.num_found == 5
    assert res.start == 1
    assert [d["v"] for d in res.docs] == ["2", "3", "4", "5"]
    assert progress_events == [(2, 4, 1), (4, 4, 2)]
    # Verify offset-based start values: 1 then 3
    starts = [call.kwargs["params"]["start"] for call in session.get.call_args_list]
    assert starts == [1, 3]
    merged_json = json.loads(res.raw_text)
    assert merged_json["response"]["start"] == 1
    assert merged_json["response"]["numFound"] == 5
    assert len(merged_json["response"]["docs"]) == 4


def test_search_all_pages_json_page_indexed_central_sonatype() -> None:
    session = MagicMock(spec=requests.Session)
    session.headers = {}

    page0 = json.dumps(
        {
            "responseHeader": {"status": 0, "params": {"version": "None"}},
            "response": {
                "numFound": 5,
                "start": 0,
                "docs": [{"g": "com.a", "a": "x", "v": "1"}, {"g": "com.a", "a": "x", "v": "2"}],
            },
        }
    )
    page1 = json.dumps(
        {
            "responseHeader": {"status": 0, "params": {"version": "None"}},
            "response": {
                "numFound": 5,
                "start": 1,
                "docs": [{"g": "com.a", "a": "x", "v": "3"}, {"g": "com.a", "a": "x", "v": "4"}],
            },
        }
    )
    page2 = json.dumps(
        {
            "responseHeader": {"status": 0, "params": {"version": "None"}},
            "response": {
                "numFound": 5,
                "start": 2,
                "docs": [{"g": "com.a", "a": "x", "v": "5"}],
            },
        }
    )
    session.get.side_effect = [
        _mock_response(text=page0),
        _mock_response(text=page1),
        _mock_response(text=page2),
    ]

    progress_events: list[tuple[int, int, int]] = []
    client = MavenClient(base_url="https://central.sonatype.com/", session=session)
    res = client.search_all_pages(
        "g:com.a AND a:x",
        core="gav",
        rows=2,
        start=0,
        on_page=lambda fetched, total, page_num: progress_events.append(
            (fetched, total, page_num)
        ),
    )

    assert res.num_found == 5
    assert [d["v"] for d in res.docs] == ["1", "2", "3", "4", "5"]
    assert progress_events == [(2, 5, 1), (4, 5, 2), (5, 5, 3)]
    starts = [call.kwargs["params"]["start"] for call in session.get.call_args_list]
    assert starts == [0, 1, 2]


def test_search_all_pages_xml_classic_solr_merges_docs() -> None:
    session = MagicMock(spec=requests.Session)
    session.headers = {}

    xml1 = """<?xml version="1.0" encoding="UTF-8"?>
    <response>
      <result name="response" numFound="3" start="0">
        <doc><str name="g">com.a</str><str name="a">x</str><str name="v">1</str></doc>
        <doc><str name="g">com.a</str><str name="a">x</str><str name="v">2</str></doc>
      </result>
    </response>
    """
    xml2 = """<?xml version="1.0" encoding="UTF-8"?>
    <response>
      <result name="response" numFound="3" start="2">
        <doc><str name="g">com.a</str><str name="a">x</str><str name="v">3</str></doc>
      </result>
    </response>
    """
    session.get.side_effect = [_mock_response(text=xml1), _mock_response(text=xml2)]

    client = MavenClient(base_url="https://search.maven.org/", session=session)
    res = client.search_all_pages("g:com.a AND a:x", wt="xml", rows=2, start=0)

    assert res.wt == "xml"
    assert [d["v"] for d in res.docs] == ["1", "2", "3"]
    assert res.raw_text.count("<doc>") == 3


def test_search_all_pages_xml_central_sonatype_wrapped_merges_docs() -> None:
    session = MagicMock(spec=requests.Session)
    session.headers = {}

    xml1 = """<SolrWrappedResponse>
      <response>
        <numFound>3</numFound>
        <start>0</start>
        <docs>
          <docs><g>com.a</g><a>x</a><v>1</v><p>jar</p><timestamp>1643061977000</timestamp></docs>
          <docs><g>com.a</g><a>x</a><v>2</v><p>jar</p><timestamp>1643061977000</timestamp></docs>
        </docs>
      </response>
    </SolrWrappedResponse>"""
    xml2 = """<SolrWrappedResponse>
      <response>
        <numFound>3</numFound>
        <start>1</start>
        <docs>
          <docs><g>com.a</g><a>x</a><v>3</v><p>jar</p><timestamp>1643061977000</timestamp></docs>
        </docs>
      </response>
    </SolrWrappedResponse>"""
    session.get.side_effect = [_mock_response(text=xml1), _mock_response(text=xml2)]

    client = MavenClient(base_url="https://central.sonatype.com/", session=session)
    res = client.search_all_pages("g:com.a AND a:x", wt="xml", rows=2, start=0)

    assert res.wt == "xml"
    assert [d["v"] for d in res.docs] == ["1", "2", "3"]
    assert res.docs[0]["timestamp"] == 1643061977000
    assert res.raw_text.count("<g>com.a</g>") == 3


def test_search_all_pages_stops_on_empty_page() -> None:
    session = MagicMock(spec=requests.Session)
    session.headers = {}

    page1 = json.dumps(
        {"response": {"numFound": 100, "start": 0, "docs": [{"g": "com.a", "a": "x", "v": "1"}]}}
    )
    page2 = json.dumps({"response": {"numFound": 100, "start": 1, "docs": []}})
    session.get.side_effect = [_mock_response(text=page1), _mock_response(text=page2)]

    client = MavenClient(session=session)
    res = client.search_all_pages("g:com.a", rows=1)

    assert len(res.docs) == 1
    assert session.get.call_count == 2

