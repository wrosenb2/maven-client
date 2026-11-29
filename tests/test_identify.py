import hashlib

import pytest

from conftest import SEARCH_ENDPOINT, doc, json_page, pom_props
from maven_client.http import make_session
from maven_client.identify import identify_jar, parse_properties
from maven_client.search import SearchClient


def client() -> SearchClient:
    return SearchClient(make_session(), "https://central.sonatype.com/")


def test_parse_properties():
    text = "# comment\n! also\n\nversion=1.0\ngroupId : org.x\nartifactId lib\nkey\\=x=y\n"
    assert parse_properties(text) == {
        "version": "1.0",
        "groupId": "org.x",
        "artifactId": "lib",
        "key=x": "y",
    }


def test_single_pom_properties(make_jar, mocked):
    jar = make_jar("whatever.jar", dict([pom_props("org.x", "lib", "1.2")]))
    r = identify_jar(jar, client())
    assert (r.status, r.method, r.coordinates) == ("identified", "pom.properties", "org.x:lib:1.2")
    assert r.sha1 == hashlib.sha1(jar.read_bytes()).hexdigest()
    assert len(mocked.calls) == 0  # no network needed


def test_invalid_location_is_ignored(make_jar, mocked):
    entry, content = pom_props("org.x", "lib", "1.2")
    jar = make_jar(
        "lib.jar",
        {
            "META-INF/maven/org.y/lib/pom.properties": content,  # groupId disagrees with path
            "META-INF/maven/org.x/pom.properties": content,  # wrong depth
            "BOOT-INF/" + entry: content,  # wrong location
        },
    )
    mocked.get(SEARCH_ENDPOINT, body=json_page([]))
    r = identify_jar(jar, client())
    assert r.status == "not_found"


def test_multiple_disambiguated_by_file_name(make_jar):
    jar = make_jar(
        "lib-1.2.jar",
        dict([pom_props("org.x", "lib", "1.2"), pom_props("org.x", "shaded-dep", "3.0")]),
    )
    r = identify_jar(jar, None)
    assert (r.status, r.coordinates) == ("identified", "org.x:lib:1.2")


def test_ambiguous_falls_back_to_sha1(make_jar, mocked):
    jar = make_jar(
        "fat.jar", dict([pom_props("org.x", "a", "1"), pom_props("org.x", "b", "2")])
    )
    mocked.get(SEARCH_ENDPOINT, body=json_page([doc("org.x", "fat", "9")]))
    warnings = []
    r = identify_jar(jar, client(), warnings.append)
    assert (r.status, r.method, r.coordinates) == ("identified", "sha1", "org.x:fat:9")
    assert warnings and "ambiguous" in warnings[0]
    assert f"1:{r.sha1}" in mocked.calls[0].request.url.replace("%3A", ":")


def test_sha1_lookup_hit(make_jar, mocked):
    jar = make_jar("plain.jar")
    mocked.get(SEARCH_ENDPOINT, body=json_page([doc("org.x", "plain", "1", p="bundle")]))
    r = identify_jar(jar, client())
    assert (r.method, r.coordinates, r.packaging) == ("sha1", "org.x:plain:1", "bundle")


def test_sha1_lookup_miss(make_jar, mocked):
    mocked.get(SEARCH_ENDPOINT, body=json_page([]))
    r = identify_jar(make_jar("plain.jar"), client())
    assert r.status == "not_found"


def test_sha1_lookup_multiple_is_error(make_jar, mocked):
    mocked.get(SEARCH_ENDPOINT, body=json_page([doc("a", "b", "1"), doc("c", "d", "2")]))
    r = identify_jar(make_jar("plain.jar"), client())
    assert r.status == "error"
    assert r.candidates == ["a:b:1", "c:d:2"]


def test_sha1_lookup_failure_is_error(make_jar, mocked):
    mocked.get(SEARCH_ENDPOINT, status=503)
    r = identify_jar(make_jar("plain.jar"), client())
    assert r.status == "error" and "lookup failed" in r.message


def test_offline_skips_lookup(make_jar):
    r = identify_jar(make_jar("plain.jar"), None)
    assert r.status == "not_found" and "--offline" in r.message


def test_not_a_zip(tmp_path):
    bad = tmp_path / "bad.jar"
    bad.write_text("nope")
    r = identify_jar(bad, None)
    assert r.status == "error" and r.sha1


@pytest.mark.parametrize("status", ["identified", "not_found"])
def test_to_json_keys(status):
    from maven_client.identify import IdentifyResult

    data = IdentifyResult(path="x.jar", status=status).to_json()
    assert set(data) == {
        "path", "sha1", "status", "method", "groupId", "artifactId", "version",
        "packaging", "coordinates", "message", "candidates",
    }
