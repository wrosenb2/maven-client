import hashlib

import pytest

from conftest import REPO
from maven_client.coords import parse_gav
from maven_client.download import (
    Downloader,
    discover_all,
    extension_for_packaging,
    fetch_checksum,
    parse_listing,
    select_artifacts,
)
from maven_client.http import MavenClientError, make_session

COORDS = parse_gav("com.google.inject:guice:5.1.0")
DIR = f"{REPO}/com/google/inject/guice/5.1.0"
CONTENT = b"jar bytes " * 1000
SHA1 = hashlib.sha1(CONTENT).hexdigest()

LISTING = """
<pre id="contents">
<a href="../">../</a>
<a href="guice-5.1.0-classes.jar" title="guice-5.1.0-classes.jar">guice-5.1.0-classes.jar</a>
<a href="guice-5.1.0-classes.jar.asc">guice-5.1.0-classes.jar.asc</a>
<a href="guice-5.1.0-classes.jar.md5">guice-5.1.0-classes.jar.md5</a>
<a href="guice-5.1.0-classes.jar.sha1">guice-5.1.0-classes.jar.sha1</a>
<a href="guice-5.1.0.jar">guice-5.1.0.jar</a>
<a href="guice-5.1.0.jar.sha1">guice-5.1.0.jar.sha1</a>
<a href="guice-5.1.0.pom">guice-5.1.0.pom</a>
<a href="maven-metadata.xml">maven-metadata.xml</a>
<a href="guice-5.1.0X.jar">bogus</a>
</pre>
"""


def warnings_sink():
    seen: list[str] = []
    return seen, seen.append


# ---------------------------------------------------------------- selection


def test_extension_for_packaging():
    assert extension_for_packaging("jar") == "jar"
    assert extension_for_packaging("bundle") == "jar"
    assert extension_for_packaging("maven-plugin") == "jar"
    assert extension_for_packaging("pom") == "pom"
    assert extension_for_packaging(None) == "jar"


def test_select_artifacts_default():
    assert select_artifacts(COORDS, "jar") == ["guice-5.1.0.jar"]


def test_select_artifacts_extras():
    names = select_artifacts(
        COORDS, "jar", pom=True, sources=True, javadoc=True, classifiers=("classes", "sources")
    )
    assert names == [
        "guice-5.1.0.jar",
        "guice-5.1.0.pom",
        "guice-5.1.0-sources.jar",
        "guice-5.1.0-javadoc.jar",
        "guice-5.1.0-classes.jar",
    ]


def test_select_artifacts_classifier_in_coords():
    assert select_artifacts(parse_gav("g:a:jar:linux:1"), "jar") == ["a-1-linux.jar"]


def test_select_artifacts_pom_packaging_dedupes():
    assert select_artifacts(COORDS, "pom", pom=True) == ["guice-5.1.0.pom"]


# ---------------------------------------------------------------- discovery


def test_parse_listing():
    assert parse_listing(LISTING, COORDS) == [
        "guice-5.1.0-classes.jar",
        "guice-5.1.0.jar",
        "guice-5.1.0.pom",
    ]


def test_discover_all_uses_listing(mocked):
    mocked.get(f"{DIR}/", body=LISTING)
    names = discover_all(make_session(), REPO + "/", COORDS, None, lambda m: None)
    assert "guice-5.1.0-classes.jar" in names


def test_discover_all_falls_back_to_ec(mocked):
    mocked.get(f"{DIR}/", status=404)
    seen, warn = warnings_sink()
    doc = {"ec": [".jar", "-sources.jar", ".pom"]}
    names = discover_all(make_session(), REPO, COORDS, doc, warn)
    assert names == ["guice-5.1.0.jar", "guice-5.1.0-sources.jar", "guice-5.1.0.pom"]
    assert seen and "listing" in seen[0]


def test_discover_all_remotecontent_skips_listing(mocked):
    names = discover_all(make_session(), "https://x/rc?filepath=", COORDS, {"ec": [".jar"]}, print)
    assert names == ["guice-5.1.0.jar"]
    assert len(mocked.calls) == 0


def test_discover_all_fails_without_sources(mocked):
    mocked.get(f"{DIR}/", body="<html></html>")
    with pytest.raises(MavenClientError):
        discover_all(make_session(), REPO, COORDS, {"ec": []}, lambda m: None)


# ---------------------------------------------------------------- checksums


def test_fetch_checksum_prefers_strongest(mocked):
    url = f"{DIR}/guice-5.1.0.jar"
    sha256 = hashlib.sha256(CONTENT).hexdigest()
    mocked.get(url + ".sha512", status=404)
    mocked.get(url + ".sha256", body=f"{sha256}  guice-5.1.0.jar\n")
    mocked.get(url + ".sha1", body=SHA1)
    assert fetch_checksum(make_session(), url) == ("sha256", sha256)


def test_fetch_checksum_ignores_garbage(mocked):
    url = f"{DIR}/guice-5.1.0.jar"
    for algo in ("sha512", "sha256", "md5"):
        mocked.get(f"{url}.{algo}", status=404)
    mocked.get(url + ".sha1", body="<html>not a checksum</html>")
    assert fetch_checksum(make_session(), url) is None


# ---------------------------------------------------------------- downloading


def register(mocked, name="guice-5.1.0.jar", body=CONTENT, sha1=SHA1):
    url = f"{DIR}/{name}"
    mocked.get(url, body=body)
    for algo in ("sha512", "sha256", "md5"):
        mocked.get(f"{url}.{algo}", status=404)
    if sha1:
        mocked.get(f"{url}.sha1", body=sha1)
    else:
        mocked.get(f"{url}.sha1", status=404)


def downloader(tmp_path, **kw):
    return Downloader(make_session(), REPO, tmp_path / "out", **kw)


def test_download_verified(mocked, tmp_path):
    register(mocked)
    [r] = downloader(tmp_path).download_all(COORDS, ["guice-5.1.0.jar"])
    assert r.status == "downloaded" and r.checksum == "sha1"
    assert r.path.read_bytes() == CONTENT
    assert r.size == len(CONTENT)


def test_download_checksum_mismatch(mocked, tmp_path):
    register(mocked, sha1="0" * 40)
    [r] = downloader(tmp_path).download_all(COORDS, ["guice-5.1.0.jar"])
    assert r.status == "failed" and "mismatch" in r.message
    assert list((tmp_path / "out").iterdir()) == []  # no target, no .part


def test_download_without_checksum_warns(mocked, tmp_path):
    register(mocked, sha1=None)
    seen, warn = warnings_sink()
    [r] = downloader(tmp_path, warn=warn).download_all(COORDS, ["guice-5.1.0.jar"])
    assert r.status == "downloaded" and r.checksum is None
    assert seen


def test_download_no_verify_skips_checksums(mocked, tmp_path):
    mocked.get(f"{DIR}/guice-5.1.0.jar", body=CONTENT)
    [r] = downloader(tmp_path, verify=False).download_all(COORDS, ["guice-5.1.0.jar"])
    assert r.status == "downloaded"
    assert len(mocked.calls) == 1


def test_download_404(mocked, tmp_path):
    register(mocked)
    mocked.replace("GET", f"{DIR}/guice-5.1.0.jar", status=404)
    [r] = downloader(tmp_path).download_all(COORDS, ["guice-5.1.0.jar"])
    assert r.status == "failed" and "404" in r.message


def test_existing_file_skipped_unless_forced(mocked, tmp_path):
    register(mocked)
    out = tmp_path / "out"
    out.mkdir()
    (out / "guice-5.1.0.jar").write_bytes(b"old")
    [r] = downloader(tmp_path).download_all(COORDS, ["guice-5.1.0.jar"])
    assert r.status == "skipped"
    assert (out / "guice-5.1.0.jar").read_bytes() == b"old"
    [r] = downloader(tmp_path, force=True).download_all(COORDS, ["guice-5.1.0.jar"])
    assert r.status == "downloaded"
    assert (out / "guice-5.1.0.jar").read_bytes() == CONTENT


def test_remotecontent_style_url(mocked, tmp_path):
    base = "https://search.maven.org/remotecontent?filepath="
    mocked.get(f"{base}com/google/inject/guice/5.1.0/guice-5.1.0.jar", body=CONTENT)
    d = Downloader(make_session(), base, tmp_path, verify=False)
    [r] = d.download_all(COORDS, ["guice-5.1.0.jar"])
    assert r.status == "downloaded"
