"""Tests for maven_client.coordinates."""

from __future__ import annotations

import pytest

from maven_client.coordinates import (
    GAV,
    join_query_parts,
    normalize_extension,
    should_default_core_gav,
)


def test_gav_parse_and_paths() -> None:
    gav = GAV.parse("com.google.guava:guava:33.0.0-jre")
    assert gav.group_id == "com.google.guava"
    assert gav.artifact_id == "guava"
    assert gav.version == "33.0.0-jre"
    assert str(gav) == "com.google.guava:guava:33.0.0-jre"
    assert gav.repo_dir == "com/google/guava/guava/33.0.0-jre"
    assert gav.artifact_filename() == "guava-33.0.0-jre.jar"
    assert gav.artifact_filename(".pom") == "guava-33.0.0-jre.pom"
    assert gav.artifact_filename("-sources.jar") == "guava-33.0.0-jre-sources.jar"
    assert (
        gav.artifact_path("-javadoc.jar")
        == "com/google/guava/guava/33.0.0-jre/guava-33.0.0-jre-javadoc.jar"
    )


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "com.example:only-two",
        "a:b:c:d",
        ":artifact:1.0",
        "group::1.0",
        "group:artifact:",
        "group:../evil:1.0",
        "group/sub:artifact:1.0",
    ],
)
def test_gav_parse_invalid(raw: str) -> None:
    with pytest.raises(ValueError):
        GAV.parse(raw)


def test_normalize_extension() -> None:
    assert normalize_extension(".jar") == ".jar"
    assert normalize_extension("pom") == ".pom"
    assert normalize_extension("-sources.jar") == "-sources.jar"
    with pytest.raises(ValueError):
        normalize_extension("   ")
    with pytest.raises(ValueError):
        normalize_extension("../evil.jar")


def test_join_query_parts() -> None:
    assert join_query_parts(["g:com.foo", "a:bar"]) == "g:com.foo AND a:bar"
    assert join_query_parts(["  guice  "]) == "guice"
    with pytest.raises(ValueError):
        join_query_parts([])
    with pytest.raises(ValueError):
        join_query_parts(["   ", ""])


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("g:com.google.inject AND a:guice", True),
        ('g:"com.google.inject" AND a:"guice"', True),
        ("(g:com.foo AND a:bar)", True),
        ("g:com.google.inject AND a:guice AND v:5.1.0", False),
        ("g:com.google.inject AND a:guice AND v:5.*", False),
        ("g:com.google.inject", False),
        ("a:guice", False),
        ("guice", False),
        ("org:something AND data:value", False),
        ("1:2d3c16092663da9041b171b8d3627cbafa8f0cb1", False),
    ],
)
def test_should_default_core_gav(query: str, expected: bool) -> None:
    assert should_default_core_gav(query) is expected
