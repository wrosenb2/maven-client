# maven-client

A CLI for searching, downloading, and identifying Java packages on Maven Central.

```sh
uv sync
uv run maven-client --help
```

Tables, progress bars, and warnings go to **stderr**. Machine-readable output goes to **stdout** (or a file), so you can pipe it.

## search

```sh
maven-client search [options] [QUERY]
```

Runs a query against the [search API](https://central.sonatype.org/search/rest-api-guide/). The positional `QUERY` and each `-q/--query` component are joined with `" AND "`. Query syntax is passed through unchanged (`g:`, `a:`, `v:`, `p:`, `l:`, `c:`, `fc:`, `1:<sha1>`, ...).

| Flag | Meaning | Default |
| --- | --- | --- |
| `-u, --url` | API base URL | `https://central.sonatype.com/` |
| `-q, --query` | Query component (repeatable) | |
| `--wt json\|xml` | Response format | `json` |
| `--core` | `core` parameter | `gav` if the query has `g:` and `a:` but no `v:` |
| `-n, --limit` | `rows` | `20` |
| `-m, --offset` | `start` (sent verbatim) | `0` |
| `-o, --output PATH\|-` / `--no-output` | Where to write the raw response | stdout if stdout isn't a terminal |
| `-p, --pretty` / `--no-pretty` | Table on stderr | on if stderr is a terminal |
| `--all-pages` | Follow pagination until exhausted | off |
| `--page-mode auto\|page\|offset` | How `--all-pages` advances `start` | `auto` |
| `--progress / --no-progress` | Progress for `--all-pages` | on if stderr is a terminal |

```sh
maven-client search -q g:com.google.inject -q a:guice --all-pages
maven-client search guice -o - | jq '.response.docs[].id'
```

**About `start`:** `central.sonatype.com` treats `start` as a *page index*: with `rows=3`, `start=1` returns results 4–6. Classic Solr mirrors treat it as a row offset. `--all-pages` detects which kind of server it's talking to by comparing the first two pages. `--page-mode` overrides the detection. With `--all-pages`, the written JSON/XML is the first response with every page's docs merged into it.

## download

```sh
maven-client download [options] <groupId:artifactId[:extension[:classifier]]:version>
```

By default this downloads only the primary artifact. Its extension comes from the packaging reported by the search API (`pom` → `.pom`, otherwise usually `.jar`). Each file is verified against the strongest checksum file available (`.sha512`, `.sha256`, `.sha1`, `.md5`). Saved paths are printed to stdout.

| Flag | Meaning | Default |
| --- | --- | --- |
| `-u, --url` | Repository base. A URL containing `?` (e.g. `https://search.maven.org/remotecontent?filepath=`) gets the path appended verbatim | `https://repo1.maven.org/maven2/` |
| `-s, --search-url` | Search API used to resolve packaging and artifact lists | `https://central.sonatype.com/` |
| `-a, --all` | Every artifact of the version (from the directory listing, falling back to the search `ec` field) | |
| `--pom`, `--sources`, `--javadoc`, `-c NAME` | Additional artifacts | |
| `-d, --output-dir` | Destination directory | `.` |
| `-f, --force` | Overwrite existing files (otherwise they are skipped) | |
| `--verify / --no-verify` | Checksum verification | on |
| `--bare` | No resolution or verification; fetch the path implied by the coordinates | |
| `--progress / --no-progress` | Progress bars | on if stderr is a terminal |
| `-p, --pretty` / `--no-pretty` | Summary table | on if stderr is a terminal |

The `remotecontent` endpoint on `central.sonatype.com` returns 404, so the default download base is repo1.

## identify

```sh
maven-client identify [options] <jar...>
```

For each jar, `identify` tries two methods in order:

1. **`pom.properties`.** It looks for `META-INF/maven/<groupId>/<artifactId>/pom.properties` whose contents agree with its path.
   - If there's exactly one, that's the answer.
   - If there are several, it keeps the one whose `<artifactId>-<version>.jar` matches the jar's file name.
   - If that still leaves more than one, it prints a warning and moves to step 2.
2. **SHA-1 lookup.** It searches `1:<sha1>` on Maven Central. Several matches are reported as an error. `--offline` skips this step.

| Flag | Meaning | Default |
| --- | --- | --- |
| `-u, --url` | Search API base URL | `https://central.sonatype.com/` |
| `--offline` | Skip the SHA-1 lookup | |
| `-o, --output PATH\|-` / `--no-output` | JSON summary | stdout if stdout isn't a terminal |
| `-p, --pretty` / `--no-pretty` | Table on stderr | on if stderr is a terminal |

The exit status is 0 only if every jar was identified.

## Development

```sh
uv run pytest              # unit + CLI tests (HTTP mocked)
uv run pytest -m network   # live smoke tests against Maven Central
```
