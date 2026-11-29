"""Smoke tests against the real Maven Central. Run with ``pytest -m network``."""

import json

import pytest
from click.testing import CliRunner

from maven_client.cli import main

pytestmark = pytest.mark.network


def test_live_search_all_pages():
    result = CliRunner().invoke(
        main, ["search", "-q", "g:com.google.inject", "-q", "a:guice", "-n", "5", "--all-pages"]
    )
    assert result.exit_code == 0, result.output
    data = json.loads(result.stdout)
    assert len(data["response"]["docs"]) == data["response"]["numFound"] >= 24


def test_live_download_and_identify(tmp_path):
    result = CliRunner().invoke(
        main, ["download", "org.apache.commons:commons-lang3:3.14.0", "-d", str(tmp_path)]
    )
    assert result.exit_code == 0, result.output
    jar = tmp_path / "commons-lang3-3.14.0.jar"
    assert jar.exists()

    result = CliRunner().invoke(main, ["identify", str(jar)])
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)[0]["coordinates"] == "org.apache.commons:commons-lang3:3.14.0"


def test_live_identify_by_sha1(tmp_path):
    # guice 5.1.0 ships without pom.properties, so this exercises the SHA-1 lookup.
    result = CliRunner().invoke(
        main, ["download", "com.google.inject:guice:5.1.0", "-d", str(tmp_path)]
    )
    assert result.exit_code == 0, result.output
    result = CliRunner().invoke(main, ["identify", str(tmp_path / "guice-5.1.0.jar")])
    assert result.exit_code == 0, result.output
    record = json.loads(result.stdout)[0]
    assert (record["method"], record["coordinates"]) == ("sha1", "com.google.inject:guice:5.1.0")
