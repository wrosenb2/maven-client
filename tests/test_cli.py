import hashlib
import json
from urllib.parse import parse_qs, urlparse

import pytest
from click.testing import CliRunner

from conftest import REPO, SEARCH_ENDPOINT, doc, json_page, pom_props
from maven_client.cli import main

DIR = f"{REPO}/com/google/inject/guice/5.1.0"
CONTENT = b"jar" * 100


def run(*args):
    # CliRunner's stdout/stderr are not ttys, so tty-dependent defaults resolve to
    # "write output to stdout" and "no table / no progress".
    return CliRunner().invoke(main, list(args))


def last_params(mocked):
    return {k: v[0] for k, v in parse_qs(urlparse(mocked.calls[-1].request.url).query).items()}


# ---------------------------------------------------------------- search


def test_search_requires_query():
    result = run("search")
    assert result.exit_code == 2
    assert "no query" in result.output


def test_search_writes_json_to_stdout_when_not_tty(mocked):
    mocked.get(SEARCH_ENDPOINT, body=json_page([doc("g", "a", "1")]))
    result = run("search", "-q", "g:g", "-q", "a:a", "-n", "5", "-m", "2")
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["response"]["docs"][0]["v"] == "1"
    assert result.stderr == ""
    assert last_params(mocked) == {
        "q": "g:g AND a:a", "rows": "5", "start": "2", "wt": "json", "core": "gav",
    }


def test_search_explicit_core_and_wt(mocked):
    mocked.get(SEARCH_ENDPOINT, body="<SolrWrappedResponse><response><numFound>0</numFound><docs/></response></SolrWrappedResponse>")
    result = run("search", "g:g AND a:a", "--core", "", "--wt", "xml", "--no-output")
    assert result.exit_code == 0, result.output
    assert result.stdout == ""
    params = parse_qs(urlparse(mocked.calls[-1].request.url).query, keep_blank_values=True)
    assert params["core"] == [""] and params["wt"] == ["xml"]


@pytest.mark.parametrize(
    "args,query",
    [
        (["-p", "guice"], "guice"),
        (["-p", "yes"], "yes"),  # a boolean-looking word is still the query
        (["-pn", "3", "on"], "on"),  # -p combines with other short options
    ],
)
def test_search_pretty_flag_takes_no_value(mocked, args, query):
    mocked.get(SEARCH_ENDPOINT, body=json_page([doc("com.example", "widget", "1.0")]))
    result = run("search", *args, "--no-output")
    assert result.exit_code == 0, result.output
    assert last_params(mocked)["q"] == query
    assert "widget" in result.stderr


def test_search_pretty_value_rejected():
    assert run("search", "guice", "--pretty=false").exit_code == 2


def test_search_no_pretty(mocked):
    mocked.get(SEARCH_ENDPOINT, body=json_page([doc("com.example", "widget", "1.0")]))
    result = run("search", "guice", "-p", "--no-pretty", "--no-output")
    assert result.exit_code == 0 and result.stderr == ""


def test_search_output_conflict():
    assert run("search", "x", "-o", "-", "--no-output").exit_code == 2


def test_search_output_file(mocked, tmp_path):
    body = json_page([doc("g", "a", "1")])
    mocked.get(SEARCH_ENDPOINT, body=body)
    out = tmp_path / "r.json"
    result = run("search", "x", "-o", str(out))
    assert result.exit_code == 0 and result.stdout == ""
    assert out.read_text() == body


def test_search_api_error(mocked):
    mocked.get(SEARCH_ENDPOINT, status=404)
    result = run("search", "x")
    assert result.exit_code == 1 and "HTTP 404" in result.stderr


# ---------------------------------------------------------------- download


def test_download_bare_makes_one_request(mocked, tmp_path):
    mocked.get(f"{DIR}/guice-5.1.0.jar", body=CONTENT)
    result = run("download", "com.google.inject:guice:5.1.0", "--bare", "-d", str(tmp_path))
    assert result.exit_code == 0, result.output
    assert len(mocked.calls) == 1
    assert result.stdout.strip() == str(tmp_path / "guice-5.1.0.jar")


def test_download_bare_all_conflict():
    assert run("download", "g:a:1", "--bare", "--all").exit_code == 2


def test_download_invalid_coords():
    assert run("download", "nope").exit_code == 2


def test_download_resolves_packaging(mocked, tmp_path):
    base = "https://repo1.maven.org/maven2/org/x/bom/1"
    mocked.get(SEARCH_ENDPOINT, body=json_page([doc("org.x", "bom", "1", p="pom")]))
    mocked.get(f"{base}/bom-1.pom", body=b"<project/>")
    mocked.get(f"{base}/bom-1.pom.sha1", body=hashlib.sha1(b"<project/>").hexdigest())
    for algo in ("sha512", "sha256"):
        mocked.get(f"{base}/bom-1.pom.{algo}", status=404)
    result = run("download", "org.x:bom:1", "-d", str(tmp_path))
    assert result.exit_code == 0, result.output
    assert (tmp_path / "bom-1.pom").read_bytes() == b"<project/>"


def test_download_search_failure_is_only_a_warning(mocked, tmp_path):
    mocked.get(SEARCH_ENDPOINT, status=500)
    mocked.get(f"{DIR}/guice-5.1.0.jar", body=CONTENT)
    result = run("download", "com.google.inject:guice:5.1.0", "-d", str(tmp_path), "--no-verify")
    assert result.exit_code == 0, result.output
    assert "warning" in result.stderr


def test_download_failure_exit_code(mocked, tmp_path):
    mocked.get(SEARCH_ENDPOINT, body=json_page([]))
    mocked.get(f"{DIR}/guice-5.1.0.jar", status=404)
    result = run("download", "com.google.inject:guice:5.1.0", "-d", str(tmp_path), "--no-verify")
    assert result.exit_code == 1
    assert "404" in result.stderr


# ---------------------------------------------------------------- identify


def test_identify_json_and_exit_codes(mocked, make_jar):
    good = make_jar("lib-1.jar", dict([pom_props("org.x", "lib", "1")]))
    plain = make_jar("plain.jar")
    mocked.get(SEARCH_ENDPOINT, body=json_page([]))

    result = run("identify", str(good))
    assert result.exit_code == 0, result.output
    [record] = json.loads(result.stdout)
    assert record["coordinates"] == "org.x:lib:1" and record["method"] == "pom.properties"

    result = run("identify", str(good), str(plain))
    assert result.exit_code == 1
    assert [r["status"] for r in json.loads(result.stdout)] == ["identified", "not_found"]


def test_identify_pretty_table(make_jar):
    good = make_jar("lib-1.jar", dict([pom_props("org.x", "lib", "1")]))
    result = run("identify", "-p", str(good), "--no-output", "--offline")
    assert result.exit_code == 0, result.output
    assert "org.x:lib:1" in result.stderr and result.stdout == ""


def test_identify_missing_file():
    assert run("identify", "/nonexistent.jar").exit_code == 2
