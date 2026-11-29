import click

from .download import download
from .identify import identify
from .search import search


@click.group()
def main():
    """Search Maven Central, download artifacts, and identify JARs."""


main.add_command(search)
main.add_command(download)
main.add_command(identify)
