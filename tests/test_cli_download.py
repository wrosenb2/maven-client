"""CLI tests for `maven-client download`."""

from __future__ import annotations

import hashlib
from pathlib import Path
from unittest.mock import MagicMock, patch

from click.testing import CliRunner

from maven_client.cli import cli


def _make_stream_response(payload: bytes) -> MagicMock:
    resp = MagicMock()
    resp.headers = {"Content-Length": str(len(payload))}
    resp.iter_content.return_value = [payload[:4], payload[4:]]
    resp.__enter__.return_value = resp
    resp.__exit__.return_value = None
    return resp


def test_download_default_jar_with_checksum_verification(tmp_path: Path) -> None:
    payload = b"fake-jar-bytes-content"
    sha1 = hashlib.sha1(payload).hexdigest()

    mock_client = MagicMock()
    mock_client.__enter__.return_value = mock_client
    mock_client.resolve_gav.return_value = {
        "g": "com.example",
        "a": "demo",
        "v": "1.0.0",
        "p": "jar",
        "ec": [".jar", ".pom", "-sources.jar"],
    }
    mock_client.stream_download.return_value = _make_stream_response(payload)
    mock_client.fetch_checksum.side_effect = (
        lambda filepath, algo, download_base_url=None: sha1 if algo == "sha1" else None
    )

    runner = CliRunner()
    with (
        patch("maven_client.cli.MavenClient", return_value=mock_client),
        patch("maven_client.cli._is_stderr_tty", return_value=False),
    ):
        res = runner.invoke(
            cli,
            ["download", "-d", str(tmp_path), "com.example:demo:1.0.0"],
        )

    assert res.exit_code == 0, res.output
    downloaded = tmp_path / "demo-1.0.0.jar"
    assert downloaded.exists()
    assert downloaded.read_bytes() == payload
    assert "verified (sha1)" in res.stderr
    mock_client.stream_download.assert_called_once_with(
        "com/example/demo/1.0.0/demo-1.0.0.jar",
        download_base_url=None,
    )


def test_download_all_artifacts(tmp_path: Path) -> None:
    payloads = {
        "com/example/demo/1.0.0/demo-1.0.0.jar": b"jar-bytes",
        "com/example/demo/1.0.0/demo-1.0.0.pom": b"<project/>",
        "com/example/demo/1.0.0/demo-1.0.0-sources.jar": b"src-bytes",
    }

    mock_client = MagicMock()
    mock_client.__enter__.return_value = mock_client
    mock_client.resolve_gav.return_value = {
        "g": "com.example",
        "a": "demo",
        "v": "1.0.0",
        "p": "jar",
        "ec": [".jar", ".pom", "-sources.jar"],
    }
    mock_client.stream_download.side_effect = (
        lambda filepath, download_base_url=None: _make_stream_response(payloads[filepath])
    )
    mock_client.fetch_checksum.side_effect = (
        lambda filepath, algo, download_base_url=None: (
            hashlib.sha256(payloads[filepath]).hexdigest() if algo == "sha256" else None
        )
    )

    runner = CliRunner()
    with (
        patch("maven_client.cli.MavenClient", return_value=mock_client),
        patch("maven_client.cli._is_stderr_tty", return_value=False),
    ):
        res = runner.invoke(
            cli,
            ["download", "--all", "-d", str(tmp_path), "com.example:demo:1.0.0"],
        )

    assert res.exit_code == 0, res.output
    assert (tmp_path / "demo-1.0.0.jar").read_bytes() == b"jar-bytes"
    assert (tmp_path / "demo-1.0.0.pom").read_bytes() == b"<project/>"
    assert (tmp_path / "demo-1.0.0-sources.jar").read_bytes() == b"src-bytes"


def test_download_checksum_mismatch_fails_and_cleans_up(tmp_path: Path) -> None:
    payload = b"corrupted-jar-bytes"
    wrong_sha1 = "0" * 40

    mock_client = MagicMock()
    mock_client.__enter__.return_value = mock_client
    mock_client.resolve_gav.return_value = {"ec": [".jar"], "p": "jar"}
    mock_client.stream_download.return_value = _make_stream_response(payload)
    mock_client.fetch_checksum.side_effect = (
        lambda filepath, algo, download_base_url=None: wrong_sha1 if algo == "sha1" else None
    )

    runner = CliRunner()
    with (
        patch("maven_client.cli.MavenClient", return_value=mock_client),
        patch("maven_client.cli._is_stderr_tty", return_value=False),
    ):
        res = runner.invoke(
            cli,
            ["download", "-d", str(tmp_path), "com.example:demo:1.0.0"],
        )

    assert res.exit_code == 1
    assert "Checksum mismatch" in res.output
    # Ensure neither target file nor partial file remains
    assert list(tmp_path.iterdir()) == []


def test_download_bare_skips_resolution_and_verification(tmp_path: Path) -> None:
    payload = b"raw-bare-jar"
    mock_client = MagicMock()
    mock_client.__enter__.return_value = mock_client
    mock_client.stream_download.return_value = _make_stream_response(payload)

    runner = CliRunner()
    with (
        patch("maven_client.cli.MavenClient", return_value=mock_client),
        patch("maven_client.cli._is_stderr_tty", return_value=False),
    ):
        res = runner.invoke(
            cli,
            [
                "download",
                "--bare",
                "--progress",
                "-u",
                "https://repo1.maven.org/maven2",
                "-d",
                str(tmp_path),
                "com.example:demo:1.0.0",
            ],
        )

    assert res.exit_code == 0, res.output
    assert (tmp_path / "demo-1.0.0.jar").read_bytes() == payload
    mock_client.resolve_gav.assert_not_called()
    mock_client.fetch_checksum.assert_not_called()
    mock_client.stream_download.assert_called_once_with(
        "com/example/demo/1.0.0/demo-1.0.0.jar",
        download_base_url="https://repo1.maven.org/maven2",
    )


def test_download_bare_with_all_is_rejected(tmp_path: Path) -> None:
    mock_client = MagicMock()
    mock_client.__enter__.return_value = mock_client

    runner = CliRunner()
    with patch("maven_client.cli.MavenClient", return_value=mock_client):
        res = runner.invoke(
            cli,
            ["download", "--bare", "--all", "-d", str(tmp_path), "com.example:demo:1.0.0"],
        )

    assert res.exit_code == 2
    assert "--all cannot be used together with --bare" in res.output


def test_download_invalid_gav() -> None:
    runner = CliRunner()
    res = runner.invoke(cli, ["download", "not-a-gav"])
    assert res.exit_code == 2
    assert "Invalid GAV coordinates" in res.output
