import pytest

from maven_client.coords import Coordinates, artifact_url, is_repo_layout, parse_gav


def test_parse_gav_three_parts():
    c = parse_gav("com.google.inject:guice:5.1.0")
    assert c == Coordinates("com.google.inject", "guice", "5.1.0")
    assert str(c) == "com.google.inject:guice:5.1.0"


def test_parse_gav_with_extension_and_classifier():
    c = parse_gav("g.h:a:jar:sources:1.0")
    assert (c.extension, c.classifier, c.version) == ("jar", "sources", "1.0")
    assert str(c) == "g.h:a:jar:sources:1.0"
    assert parse_gav("g:a:pom:1.0").extension == "pom"


@pytest.mark.parametrize("bad", ["", "g:a", "g::v", "g:a:b:c:d:v", "g:a/b:1", "g:..:1"])
def test_parse_gav_invalid(bad):
    with pytest.raises(ValueError):
        parse_gav(bad)


def test_paths():
    c = parse_gav("com.google.inject:guice:5.1.0")
    assert c.dir_path() == "com/google/inject/guice/5.1.0"
    assert c.file_name("jar") == "guice-5.1.0.jar"
    assert c.file_name("jar", "sources") == "guice-5.1.0-sources.jar"
    assert c.file_path("guice-5.1.0.pom") == "com/google/inject/guice/5.1.0/guice-5.1.0.pom"


@pytest.mark.parametrize(
    "base,expected",
    [
        ("https://repo1.maven.org/maven2/", "https://repo1.maven.org/maven2/a/b.jar"),
        ("https://repo1.maven.org/maven2", "https://repo1.maven.org/maven2/a/b.jar"),
        (
            "https://search.maven.org/remotecontent?filepath=",
            "https://search.maven.org/remotecontent?filepath=a/b.jar",
        ),
    ],
)
def test_artifact_url(base, expected):
    assert artifact_url(base, "a/b.jar") == expected


def test_is_repo_layout():
    assert is_repo_layout("https://repo1.maven.org/maven2/")
    assert not is_repo_layout("https://x/remotecontent?filepath=")
