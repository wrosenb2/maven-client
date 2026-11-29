# maven-client

Search Maven Central, download artifacts by Maven coordinates, and identify local JARs.

```sh
uv sync
uv run maven-client search -q 'g:com.google.guava' 'a:guava'
uv run maven-client download com.google.guava:guava:33.4.8-jre
uv run maven-client identify guava-33.4.8-jre.jar
uv run pytest
```

Use `--help` on each subcommand for its options. Search and identify send
machine-readable output to redirected stdout and use stderr for tables.
Use `-o PATH` to save output explicitly and `--pretty` to show the table.

Search and SHA-1 lookup default to `central.sonatype.com`. Downloads use
`search.maven.org/remotecontent`, which is where Sonatype serves that route.
Use download's `--url` to select a direct Maven repository. The `--all`
option requires a repository with a browsable version directory. Downloads
verify checksums by default. Use `--bare` to fetch the primary JAR directly.

Identify uses embedded Maven coordinates first, then looks up the JAR's
SHA-1 when those coordinates cannot be resolved. It returns exit code 1
if any input is unidentified or fails.

Use `search --all-pages` to collect every result starting at `--offset`.
In this mode, `--limit` controls the page size. Output is one combined
response. Progress is shown on stderr by default and can be disabled with
`--no-progress`.

## Project structure

```text
maven-client/
├── maven_client/
│   ├── __init__.py
│   ├── cli.py          # Click entry point and command registration
│   ├── search.py       # Solr queries, response parsing, and pagination
│   ├── download.py     # Artifact discovery, checksums, and downloads
│   ├── identify.py     # Embedded JAR metadata and SHA-1 lookup
│   ├── http.py         # Shared HTTP requests and URL handling
│   └── output.py       # Shared output options, raw writes, and tables
├── tests/
│   └── test_cli.py
├── main.py             # Compatibility wrapper for python main.py
├── pyproject.toml      # Package configuration and installed entry point
├── uv.lock
├── README.md
├── .python-version
└── .gitignore
```
