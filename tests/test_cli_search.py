"""CLI tests for `maven-client search`."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock, patch

from click.testing import CliRunner

from maven_client.api import SearchResult
from maven_client.cli import cli


def _make_search_result(
    *,
    wt: str = "json",
    docs: list[dict[str, object]] | None = None,
) -> SearchResult:
    if docs is None:
        docs = [
            {
                "g": "com.google.inject",
                "a": "guice",
                "v": "5.1.0",
                "p": "jar",
                "timestamp": 1640995200000,
            }
        ]
    if wt == "json":
        raw = json.dumps({"response": {"numFound": len(docs), "start": 0, "docs": docs}})
    else:
        raw = "<response><result name='response' numFound='1' start='0'/></response>"
    return SearchResult(
        raw_text=raw,
        wt=wt,
        num_found=len(docs),
        start=0,
        docs=docs,
        url="https://central.sonatype.com/solrsearch/select",
    )


def test_search_requires_query() -> None:
    runner = CliRunner()
    res = runner.invoke(cli, ["search"])
    assert res.exit_code == 2
    assert "At least one query component is required" in res.output


def test_search_joins_query_parts_and_auto_sets_core_gav() -> None:
    runner = CliRunner()
    mock_client = MagicMock()
    mock_client.__enter__.return_value = mock_client
    mock_client.search.return_value = _make_search_result()

    with (
        patch("maven_client.cli.MavenClient", return_value=mock_client) as client_cls,
        patch("maven_client.cli._is_stdout_tty", return_value=False),
        patch("maven_client.cli._is_stderr_tty", return_value=False),
    ):
        res = runner.invoke(
            cli,
            [
                "search",
                "-q",
                "g:com.google.inject",
                "-q",
                "a:guice",
                "-n",
                "5",
                "-m",
                "10",
            ],
        )

    assert res.exit_code == 0, res.output
    client_cls.assert_called_once_with(base_url="https://central.sonatype.com/")
    mock_client.search.assert_called_once_with(
        "g:com.google.inject AND a:guice",
        wt="json",
        core="gav",
        rows=5,
        start=10,
    )
    # Non-TTY stdout writes raw JSON to stdout
    parsed = json.loads(res.stdout)
    assert parsed["response"]["numFound"] == 1


def test_search_combines_flag_and_positional_query_and_respects_core_override() -> None:
    runner = CliRunner()
    mock_client = MagicMock()
    mock_client.__enter__.return_value = mock_client
    mock_client.search.return_value = _make_search_result()

    with (
        patch("maven_client.cli.MavenClient", return_value=mock_client),
        patch("maven_client.cli._is_stdout_tty", return_value=True),
        patch("maven_client.cli._is_stderr_tty", return_value=False),
    ):
        res = runner.invoke(
            cli,
            ["search", "-q", "g:com.google.inject", "--core", "", "a:guice"],
        )

    assert res.exit_code == 0, res.output
    mock_client.search.assert_called_once_with(
        "g:com.google.inject AND a:guice",
        wt="json",
        core=None,
        rows=20,
        start=0,
    )
    # TTY stdout defaults to no raw output
    assert res.stdout == ""


def test_search_pretty_flag_variants_and_output_file(tmp_path: Path) -> None:
    runner = CliRunner()
    out_file = tmp_path / "result.xml"
    mock_client = MagicMock()
    mock_client.__enter__.return_value = mock_client
    mock_client.search.return_value = _make_search_result(wt="xml")

    with (
        patch("maven_client.cli.MavenClient", return_value=mock_client),
        patch("maven_client.cli._is_stdout_tty", return_value=False),
        patch("maven_client.cli._is_stderr_tty", return_value=False),
    ):
        res = runner.invoke(
            cli,
            [
                "search",
                "--wt",
                "xml",
                "-p",
                "-o",
                str(out_file),
                "guice",
            ],
        )

    assert res.exit_code == 0, res.output
    assert out_file.read_text(encoding="utf-8").startswith("<response>")
    assert "com.google.inject" in res.stderr
    assert "guice" in res.stderr
    assert res.stdout == ""


def test_search_pretty_equals_false_and_no_output() -> None:
    runner = CliRunner()
    mock_client = MagicMock()
    mock_client.__enter__.return_value = mock_client
    mock_client.search.return_value = _make_search_result()

    with (
        patch("maven_client.cli.MavenClient", return_value=mock_client),
        patch("maven_client.cli._is_stdout_tty", return_value=False),
        patch("maven_client.cli._is_stderr_tty", return_value=True),
    ):
        res = runner.invoke(
            cli,
            ["search", "--pretty=false", "--no-output", "guice"],
        )

    assert res.exit_code == 0, res.output
    assert res.stdout == ""
    assert res.stderr == ""


def test_search_output_and_no_output_conflict() -> None:
    runner = CliRunner()
    res = runner.invoke(cli, ["search", "-o", "-", "--no-output", "guice"])
    assert res.exit_code == 2
    assert "Cannot specify both --output and --no-output" in res.output


def test_search_all_pages_with_progress_and_json_output() -> None:
    runner = CliRunner()
    mock_client = MagicMock()
    mock_client.__enter__.return_value = mock_client

    docs = [
        {"g": "com.google.inject", "a": "guice", "v": "5.0.0", "p": "jar", "timestamp": 1640995200000},
        {"g": "com.google.inject", "a": "guice", "v": "5.1.0", "p": "jar", "timestamp": 1640995200000},
    ]

    def fake_search_all_pages(query, *, wt, core, rows, start, on_page=None):
        if on_page is not None:
            on_page(1, 2, 1)
            on_page(2, 2, 2)
        return _make_search_result(wt=wt, docs=docs)

    mock_client.search_all_pages.side_effect = fake_search_all_pages

    with (
        patch("maven_client.cli.MavenClient", return_value=mock_client),
        patch("maven_client.cli._is_stdout_tty", return_value=False),
        patch("maven_client.cli._is_stderr_tty", return_value=True),
    ):
        res = runner.invoke(
            cli,
            ["search", "--all-pages", "--no-pretty", "-n", "1", "g:com.google.inject AND a:guice"],
        )

    assert res.exit_code == 0, res.output
    mock_client.search.assert_not_called()
    mock_client.search_all_pages.assert_called_once()
    parsed = json.loads(res.stdout)
    assert len(parsed["response"]["docs"]) == 2
    # Progress indicator rendered to stderr by default when stderr is a tty
    assert "Fetching search results" in res.stderr


def test_search_all_pages_no_progress() -> None:
    runner = CliRunner()
    mock_client = MagicMock()
    mock_client.__enter__.return_value = mock_client
    mock_client.search_all_pages.return_value = _make_search_result()

    with (
        patch("maven_client.cli.MavenClient", return_value=mock_client),
        patch("maven_client.cli._is_stdout_tty", return_value=True),
        patch("maven_client.cli._is_stderr_tty", return_value=True),
    ):
        res = runner.invoke(
            cli,
            ["search", "--all-pages", "--no-progress", "--no-pretty", "guice"],
        )

    assert res.exit_code == 0, res.output
    assert res.stderr == ""
    assert res.stdout == ""
    _, kwargs = mock_client.search_all_pages.call_args
    assert "on_page" not in kwargs


def test_search_all_pages_rejects_zero_limit() -> None:
    runner = CliRunner()
    res = runner.invoke(cli, ["search", "--all-pages", "-n", "0", "guice"])
    assert res.exit_code == 2
    assert "--limit must be greater than 0 when using --all-pages" in res.output


def test_search_table_sorts_most_recent_versions_first_by_default() -> None:
    runner = CliRunner()
    mock_client = MagicMock()
    mock_client.__enter__.return_value = mock_client
    mock_client.search.return_value = _make_search_result(
        docs=[
            {"g": "com.google.inject", "a": "guice", "v": "4.0", "p": "jar", "timestamp": 1430253206000},
            {"g": "com.google.inject", "a": "guice", "v": "7.0.0", "p": "jar", "timestamp": 1683849600000},
            {"g": "com.google.inject", "a": "guice", "v": "6.0.0", "p": "jar", "timestamp": 1683849600000},
            {"g": "com.google.inject", "a": "guice", "v": "7.0.0-rc1", "p": "jar", "timestamp": 1683158400000},
        ]
    )

    with (
        patch("maven_client.cli.MavenClient", return_value=mock_client),
        patch("maven_client.cli._is_stdout_tty", return_value=True),
        patch("maven_client.cli._is_stderr_tty", return_value=False),
    ):
        res = runner.invoke(
            cli,
            ["search", "-p", "-q", "g:com.google.inject", "-q", "a:guice"],
        )

    assert res.exit_code == 0, res.output
    # Newest first; same timestamp tie-broken by version descending (7.0.0 before 6.0.0)
    idx_700 = res.stderr.index("7.0.0 ")
    idx_600 = res.stderr.index("6.0.0 ")
    idx_rc1 = res.stderr.index("7.0.0-rc1")
    idx_40 = res.stderr.index("4.0 ")
    assert idx_700 < idx_600 < idx_rc1 < idx_40


def test_search_table_sort_version_and_none() -> None:
    runner = CliRunner()
    mock_client = MagicMock()
    mock_client.__enter__.return_value = mock_client
    mock_client.search.return_value = _make_search_result(
        docs=[
            {"g": "com.example", "a": "lib", "v": "4.2.0", "p": "jar", "timestamp": 1700000000000},
            {"g": "com.example", "a": "lib", "v": "4.10.0", "p": "jar", "timestamp": 1600000000000},
            {"g": "com.example", "a": "lib", "v": "4.10.0-rc1", "p": "jar", "timestamp": 1650000000000},
        ]
    )

    with (
        patch("maven_client.cli.MavenClient", return_value=mock_client),
        patch("maven_client.cli._is_stdout_tty", return_value=True),
        patch("maven_client.cli._is_stderr_tty", return_value=False),
    ):
        res_ver = runner.invoke(cli, ["search", "-p", "--sort", "version", "lib"])
        res_none = runner.invoke(cli, ["search", "-p", "--sort", "none", "lib"])

    assert res_ver.exit_code == 0, res_ver.output
    assert (
        res_ver.stderr.index("4.10.0 ")
        < res_ver.stderr.index("4.10.0-rc1")
        < res_ver.stderr.index("4.2.0 ")
    )

    assert res_none.exit_code == 0, res_none.output
    assert (
        res_none.stderr.index("4.2.0 ")
        < res_none.stderr.index("4.10.0 ")
        < res_none.stderr.index("4.10.0-rc1")
    )

