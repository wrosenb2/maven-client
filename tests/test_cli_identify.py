"""CLI tests for `maven-client identify`."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock, patch
import zipfile

from click.testing import CliRunner

from maven_client.cli import cli
from maven_client.identify import compute_sha1


def _write_jar(path: Path, entries: dict[str, str | bytes]) -> Path:
    with zipfile.ZipFile(path, "w") as zf:
        for name, content in entries.items():
            zf.writestr(name, content)
    return path


def test_identify_multiple_jars_json_and_pretty(tmp_path: Path) -> None:
    jar_pom = _write_jar(
        tmp_path / "alpha-1.0.jar",
        {
            "META-INF/maven/com.example/alpha/pom.properties": (
                "groupId=com.example\nartifactId=alpha\nversion=1.0\n"
            )
        },
    )
    jar_sha1 = _write_jar(tmp_path / "beta.jar", {"pkg/Beta.class": b"beta-bytes"})
    jar_unknown = _write_jar(tmp_path / "unknown.jar", {"pkg/U.class": b"unknown-bytes"})

    sha1_beta = compute_sha1(jar_sha1)

    mock_client = MagicMock()
    mock_client.__enter__.return_value = mock_client
    mock_client.lookup_sha1.side_effect = (
        lambda digest: [{"g": "org.acme", "a": "beta", "v": "2.3.4"}]
        if digest == sha1_beta
        else []
    )

    runner = CliRunner()
    with (
        patch("maven_client.cli.MavenClient", return_value=mock_client),
        patch("maven_client.cli._is_stdout_tty", return_value=False),
        patch("maven_client.cli._is_stderr_tty", return_value=False),
    ):
        res = runner.invoke(
            cli,
            [
                "identify",
                "-p",
                str(jar_pom),
                str(jar_sha1),
                str(jar_unknown),
            ],
        )

    assert res.exit_code == 0, res.output
    data = json.loads(res.stdout)
    assert len(data) == 3
    assert data[0]["gav"] == "com.example:alpha:1.0"
    assert data[0]["method"] == "pom.properties"
    assert data[1]["gav"] == "org.acme:beta:2.3.4"
    assert data[1]["method"] == "sha1"
    assert data[2]["found"] is False
    assert data[2]["gav"] is None

    # Pretty table printed to stderr
    assert "JAR Identification Results" in res.stderr
    assert "com.example" in res.stderr
    assert "org.acme" in res.stderr


def test_identify_ambiguous_pom_warns_to_stderr(tmp_path: Path) -> None:
    jar = _write_jar(
        tmp_path / "fat.jar",
        {
            "META-INF/maven/com.a/lib-a/pom.properties": (
                "groupId=com.a\nartifactId=lib-a\nversion=1.0\n"
            ),
            "META-INF/maven/com.b/lib-b/pom.properties": (
                "groupId=com.b\nartifactId=lib-b\nversion=2.0\n"
            ),
        },
    )

    mock_client = MagicMock()
    mock_client.__enter__.return_value = mock_client
    mock_client.lookup_sha1.return_value = []

    runner = CliRunner()
    with (
        patch("maven_client.cli.MavenClient", return_value=mock_client),
        patch("maven_client.cli._is_stdout_tty", return_value=True),
        patch("maven_client.cli._is_stderr_tty", return_value=False),
    ):
        res = runner.invoke(cli, ["identify", "--no-pretty", str(jar)])

    assert res.exit_code == 0, res.output
    assert "Warning:" in res.stderr
    assert "multiple valid pom.properties" in res.stderr
    assert res.stdout == ""


def test_identify_multiple_sha1_matches_exits_nonzero(tmp_path: Path) -> None:
    jar = _write_jar(tmp_path / "collide.jar", {"A.class": b"123"})

    mock_client = MagicMock()
    mock_client.__enter__.return_value = mock_client
    mock_client.lookup_sha1.return_value = [
        {"g": "com.a", "a": "x", "v": "1.0"},
        {"g": "com.b", "a": "y", "v": "1.0"},
    ]

    runner = CliRunner()
    with patch("maven_client.cli.MavenClient", return_value=mock_client):
        res = runner.invoke(cli, ["identify", str(jar)])

    assert res.exit_code == 1
    assert "Multiple Maven Central matches" in res.output
