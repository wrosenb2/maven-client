import sys
from pathlib import Path

import click
from rich.console import Console
from rich.table import Table
from rich.text import Text


class PrettyCommand(click.Command):
    def parse_args(self, ctx, args):
        rewritten = []
        index = 0
        while index < len(args):
            arg = args[index]
            if arg == "--":
                rewritten.extend(args[index:])
                break
            if arg in ("-p", "--pretty"):
                value = args[index + 1].lower() if index + 1 < len(args) else ""
                if value in {"true", "false", "yes", "no", "1", "0", "on", "off", "t", "f", "y", "n"}:
                    rewritten.append(f"--pretty={value}")
                    index += 2
                    continue
                arg = "--pretty=true"
            elif arg.startswith("-p="):
                arg = "--pretty=" + arg[3:]
            elif arg == "--no-pretty":
                arg = "--pretty=false"
            rewritten.append(arg)
            if arg in {"-u", "--url", "-q", "--query", "--wt", "--core", "-n",
                       "--limit", "-m", "--offset", "-o", "--output"} and index + 1 < len(args):
                index += 1
                rewritten.append(args[index])
            index += 1
        return super().parse_args(ctx, rewritten)


def output_options(command):
    options = [
        click.option("-o", "--output", type=click.Path(dir_okay=False, allow_dash=True)),
        click.option("--no-output", is_flag=True),
        click.option("-p", "--pretty", type=click.BOOL, metavar="[BOOL]"),
        click.option("--no-pretty", is_flag=True, expose_value=False),
    ]
    for option in reversed(options):
        command = option(command)
    return command


def output_settings(output, no_output, pretty):
    if output is not None and no_output:
        raise click.UsageError("--output and --no-output are mutually exclusive")
    if output is None and not no_output and not sys.stdout.isatty():
        output = "-"
    return output, sys.stderr.isatty() if pretty is None else pretty


def write_output(output, body):
    if output == "-":
        click.echo(body, nl=False)
    elif output is not None:
        try:
            Path(output).write_bytes(body)
        except OSError as exc:
            raise click.ClickException(str(exc)) from exc


def show_table(columns, rows, *, caption=None):
    table = Table(caption=caption)
    for _, label in columns:
        table.add_column(label)
    for row in rows:
        table.add_row(*(Text(str(row.get(key) or "")) for key, _ in columns))
    Console(stderr=True).print(table)
