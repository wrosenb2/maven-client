# maven-client

A Python CLI tool for searching, downloading, and identifying Java packages via [Maven Central's REST API](https://central.sonatype.org/search/rest-api-guide/).

## Installation

Managed with `uv`:

```bash
uv sync
uv run maven-client --help
```

## Commands

### `search`

Search Maven Central packages using Solr query syntax:

```bash
maven-client search [OPTIONS] [QUERY]
```

Examples:

```bash
# Basic keyword search
maven-client search guice

# Combine multiple query components (joined with " AND "); auto-enables --core=gav
maven-client search -q g:com.google.inject -q a:guice -n 10

# Fetch all pages of results (with progress indicator on stderr by default)
maven-client search --all-pages -q g:com.google.inject -q a:guice

# Output raw XML to a file while showing a Rich table on stderr
maven-client search --wt xml -p -o results.xml "g:org.slf4j AND a:slf4j-api"
```

### `download`

Download artifacts for a specific `groupId:artifactId:version` coordinate:

```bash
maven-client download [OPTIONS] <g:a:v>
```

Examples:

```bash
# Download primary JAR with checksum verification
maven-client download com.google.inject:guice:5.1.0

# Download all published artifacts (.jar, .pom, -sources.jar, -javadoc.jar, etc.)
maven-client download --all -d ./libs com.google.inject:guice:5.1.0

# Skip metadata resolution & checksum verification, downloading from a custom repo URL
maven-client download --bare -u https://repo1.maven.org/maven2 com.google.inject:guice:5.1.0
```

### `identify`

Identify Maven coordinates for one or more local JAR files using embedded `META-INF/maven/<g>/<a>/pom.properties` metadata and Maven Central SHA-1 lookup (`1:<sha1>`):

```bash
maven-client identify [OPTIONS] <jar...>
```

Examples:

```bash
# Pretty table on stderr and JSON summary to stdout when piped
maven-client identify app.jar lib/*.jar | jq .

# Write JSON summary to a file
maven-client identify -p -o summary.json lib/*.jar
```

## Development

```bash
uv run pytest -v
```
