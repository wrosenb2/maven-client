"""HTTP session setup and shared error type."""

from __future__ import annotations

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from maven_client import __version__

DEFAULT_TIMEOUT = 30.0
USER_AGENT = f"maven-client/{__version__}"


class MavenClientError(Exception):
    """An expected, user-facing failure (bad response, not found, ...)."""


class TimeoutSession(requests.Session):
    """A session that applies a default timeout to every request."""

    def __init__(self, timeout: float = DEFAULT_TIMEOUT):
        super().__init__()
        self.timeout = timeout

    def request(self, method, url, **kwargs):  # type: ignore[override]
        kwargs.setdefault("timeout", self.timeout)
        return super().request(method, url, **kwargs)


def make_session(timeout: float = DEFAULT_TIMEOUT, retries: int = 3) -> TimeoutSession:
    session = TimeoutSession(timeout)
    session.headers["User-Agent"] = USER_AGENT
    retry = Retry(
        total=retries,
        backoff_factor=0.5,
        status_forcelist=(429, 500, 502, 503, 504),
        allowed_methods=("GET", "HEAD"),
        raise_on_status=False,
    )
    adapter = HTTPAdapter(max_retries=retry)
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    return session


def describe_error(exc: requests.RequestException) -> str:
    if isinstance(exc, requests.Timeout):
        return f"request timed out: {exc.request.url if exc.request else ''}".rstrip(": ")
    if isinstance(exc, requests.ConnectionError):
        return f"connection failed: {exc}"
    return str(exc)
