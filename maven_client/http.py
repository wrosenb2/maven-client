import click
import requests


def get(url, **kwargs):
    response = None
    try:
        response = requests.get(url, timeout=(5, 30), **kwargs)
        response.raise_for_status()
        return response
    except requests.RequestException as exc:
        if response is not None:
            response.close()
        raise click.ClickException(str(exc)) from exc


def endpoint(base, path):
    return base.rstrip("/") + "/" + path
