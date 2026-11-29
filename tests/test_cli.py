import hashlib
import json
import zipfile

import pytest
import requests
from click.testing import CliRunner

from maven_client.cli import main


@pytest.fixture
def http(monkeypatch):
    calls = []
    replies = []

    def get(url, **kwargs):
        calls.append((url, kwargs))
        status, body = replies.pop(0)
        response = requests.Response()
        response.url = url
        response.status_code = status
        response._content = body
        response._content_consumed = True
        return response

    monkeypatch.setattr(requests, "get", get)
    return calls, replies


def response(*docs):
    return json.dumps({"response": {"numFound": len(docs), "docs": docs}}).encode()


@pytest.mark.parametrize("body", [
    b'<response><result name="response" numFound="1"><doc><str name="a">guice</str></doc></result></response>',
    b'<SolrWrappedResponse><response><numFound>1</numFound><docs><docs><a>guice</a></docs></docs></response></SolrWrappedResponse>',
])
def test_search_query_and_xml(http, body):
    calls, replies = http
    replies.append((200, body))
    result = CliRunner().invoke(main, ["search", "-q", "g:example", "--wt", "xml", "-p", "a:guice"])
    assert result.exit_code == 0, result.output
    assert result.stdout_bytes == body
    assert "guice" in result.stderr
    assert calls[0][1]["params"] == dict(q="g:example AND a:guice", wt="xml", rows=20, start=0, core="gav")


@pytest.mark.parametrize("args", [["--no-pretty"], ["--pretty=false"], ["-p", "false"]])
def test_search_suppresses_outputs(http, args):
    _, replies = http
    replies.append((200, response()))
    result = CliRunner().invoke(main, ["search", "--no-output", *args, "hello"])
    assert result.exit_code == 0
    assert not result.output


def test_search_requires_query():
    assert CliRunner().invoke(main, ["search"]).exit_code == 2


def test_download_bare(http, tmp_path):
    calls, replies = http
    replies.append((200, b"jar"))
    result = CliRunner().invoke(main, ["download", "--bare", "-o", str(tmp_path), "org.example:app:1"])
    assert result.exit_code == 0, result.output
    assert (tmp_path / "app-1.jar").read_bytes() == b"jar"
    assert len(calls) == 1
    assert calls[0][1]["params"]["filepath"] == "org/example/app/1/app-1.jar"


def test_verified_download_failure_preserves_existing_file(http, tmp_path):
    _, replies = http
    replies.extend([(404, b""), (200, hashlib.sha1(b"expected").hexdigest().encode()), (200, b"wrong")])
    target = tmp_path / "app-1.jar"
    target.write_bytes(b"existing")
    result = CliRunner().invoke(main, ["download", "-u", "https://example.org", "-o", str(tmp_path), "org:app:1"])
    assert result.exit_code == 1
    assert "Checksum mismatch" in result.stderr
    assert list(tmp_path.iterdir()) == [target]
    assert target.read_bytes() == b"existing"


def test_download_all(http, tmp_path):
    calls, replies = http
    listing = b'<a href="app-1.jar">JAR</a><a href="app-1.pom">POM</a><a href="app-1.jar.sha1">Checksum</a>'
    replies.extend([(200, listing), (200, b"jar"), (200, b"pom")])
    result = CliRunner().invoke(
        main, ["download", "--all", "--no-verify", "-u", "https://example.org", "-o", str(tmp_path), "org:app:1"]
    )
    assert result.exit_code == 0, result.output
    assert {path.name for path in tmp_path.iterdir()} == {"app-1.jar", "app-1.pom"}
    assert calls[0][0] == "https://example.org/org/app/1/"


def test_identify_embedded_and_hash(http, tmp_path):
    calls, replies = http
    local = tmp_path / "app-1.jar"
    ambiguous = tmp_path / "renamed.jar"
    with zipfile.ZipFile(local, "w") as jar:
        jar.writestr("META-INF/maven/org/app/pom.properties", "groupId=org\nartifactId=app\nversion=1")
        jar.writestr("META-INF/maven/org/other/pom.properties", "groupId=org\nartifactId=other\nversion=1")
    ambiguous.write_bytes(local.read_bytes())
    replies.append((200, response(dict(g="org", a="app", v="1"))))
    result = CliRunner().invoke(main, ["identify", str(local), str(ambiguous)])
    assert result.exit_code == 0, result.output
    assert [row["source"] for row in json.loads(result.stdout)] == ["pom.properties", "sha1"]
    assert "ambiguous" in result.stderr
    assert calls[0][1]["params"]["q"] == "1:" + hashlib.sha1(ambiguous.read_bytes()).hexdigest()


def test_identify_multiple_sha1_matches(http, tmp_path):
    _, replies = http
    jar_path = tmp_path / "unknown.jar"
    with zipfile.ZipFile(jar_path, "w"):
        pass
    replies.append((200, response({}, {})))
    result = CliRunner().invoke(main, ["identify", str(jar_path)])
    assert result.exit_code == 1
    assert json.loads(result.stdout)[0]["status"] == "error"
    assert "multiple matches" in result.stderr


def test_search_all_pages_advances_by_actual_count(http):
    calls, replies = http
    for names in (["a"], ["b", "c"]):
        replies.append((200, json.dumps({
            "response": {"numFound": 5, "start": 2, "docs": [{"a": name} for name in names]}
        }).encode()))
    result = CliRunner().invoke(main, ["search", "--all-pages", "-u", "https://search.maven.org/", "-m", "2", "-n", "2", "example"])
    assert result.exit_code == 0, result.output
    assert [call[1]["params"]["start"] for call in calls] == [2, 3]
    assert [doc["a"] for doc in json.loads(result.stdout)["response"]["docs"]] == ["a", "b", "c"]
    assert "Fetched 2 page(s), 3 result(s)" in result.stderr


def test_search_all_pages_combines_xml_and_stops_on_empty_page(http):
    calls, replies = http
    for docs in ('<doc><str name="a">first</str></doc>', '<doc><str name="a">second</str></doc>', ''):
        replies.append((200, f'<response><result name="response" numFound="10">{docs}</result></response>'.encode()))
    result = CliRunner().invoke(main, ["search", "--all-pages", "-u", "https://search.maven.org/", "--no-progress", "--wt", "xml", "example"])
    assert result.exit_code == 0, result.output
    assert [call[1]["params"]["start"] for call in calls] == [0, 1, 2]
    assert 'first' in result.stdout and 'second' in result.stdout
    assert result.stderr == ""


def test_search_all_pages_includes_adjacent_sonatype_pages_in_table(http):
    calls, replies = http
    for page, names in enumerate((["skip-this", "first-page"], ["second-page", "last-row"])):
        replies.append((200, json.dumps({
            "response": {"numFound": 4, "start": page, "docs": [{"a": name} for name in names]}
        }).encode()))

    result = CliRunner().invoke(main, ["search", "--all-pages", "--pretty", "-m", "1", "-n", "2", "example"])

    assert result.exit_code == 0, result.output
    assert [call[1]["params"]["start"] for call in calls] == [0, 1]
    assert "skip-this" not in result.stderr
    assert "first-page" in result.stderr
    assert "second-page" in result.stderr
    assert json.loads(result.stdout)["response"]["start"] == 1


def test_search_table_sorts_release_dates_across_pages(http):
    _, replies = http
    original = [
        {"a": "older", "timestamp": 1704067200000},
        {"a": "unknown", "timestamp": "invalid"},
        {"a": "newer", "timestamp": 1735689600000},
        {"a": "undated"},
    ]
    for page in range(2):
        replies.append((200, json.dumps({
            "response": {"numFound": 4, "docs": original[page * 2:page * 2 + 2]}
        }).encode()))

    result = CliRunner().invoke(
        main, ["search", "--all-pages", "--no-progress", "--pretty", "-n", "2", "example"]
    )

    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["response"]["docs"] == original
    assert "Release date" in result.stderr
    assert result.stderr.index("newer") < result.stderr.index("older") < result.stderr.index("unknown")
    assert "2025-01-01" in next(line for line in result.stderr.splitlines() if "newer" in line)
    assert "2024-01-01" in next(line for line in result.stderr.splitlines() if "older" in line)
