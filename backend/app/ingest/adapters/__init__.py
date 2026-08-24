"""ATS board adapters (blueprint §6). Each platform module exposes:

    PLATFORM: str
    fetch_all(token: str) -> list[RawJob]     # raises AdapterError on HTTP/parse failure
    health_check(token: str) -> bool

Shared plumbing lives here: AdapterError, the rate-limited HTTP helper, and
get_adapter() for platform lookup by name.
"""

from __future__ import annotations

import importlib
import time
from types import ModuleType

import httpx

REQUEST_TIMEOUT = 30.0
USER_AGENT = "resume-to-roles-prototype/0.1 (job-board ingestion; python-httpx)"

# Blueprint §6.2: self-imposed ~1 req/s per platform, regardless of board size.
_MIN_REQUEST_INTERVAL = 1.0
_last_request_at: dict[str, float] = {}

_PLATFORMS = ("greenhouse", "lever", "ashby")


class AdapterError(Exception):
    """Board fetch failed: HTTP error, malformed JSON, or unexpected response shape."""


def get_adapter(platform: str) -> ModuleType:
    """Return the adapter module for a platform name.

    Imported lazily so this package's __init__ never imports its own submodules
    at module load (the submodules import AdapterError/fetch_json from here).
    """
    if platform not in _PLATFORMS:
        raise AdapterError(f"Unknown ATS platform: {platform!r} (expected one of {_PLATFORMS})")
    return importlib.import_module(f"{__name__}.{platform}")


def _throttle(platform: str) -> None:
    """Sleep just enough to keep this process under ~1 request/second/platform."""
    last = _last_request_at.get(platform)
    if last is not None:
        elapsed = time.monotonic() - last
        if elapsed < _MIN_REQUEST_INTERVAL:
            time.sleep(_MIN_REQUEST_INTERVAL - elapsed)
    _last_request_at[platform] = time.monotonic()


def fetch_json(platform: str, url: str, params: dict[str, str] | None = None):
    """GET a board endpoint and return decoded JSON; every failure mode → AdapterError."""
    _throttle(platform)
    try:
        response = httpx.get(
            url,
            params=params,
            headers={"User-Agent": USER_AGENT},
            timeout=REQUEST_TIMEOUT,
            follow_redirects=True,
        )
    except httpx.HTTPError as exc:
        raise AdapterError(f"{platform}: request to {url} failed: {exc}") from exc
    if response.status_code != 200:
        raise AdapterError(f"{platform}: HTTP {response.status_code} from {url}")
    try:
        return response.json()
    except ValueError as exc:  # json.JSONDecodeError subclasses ValueError
        raise AdapterError(f"{platform}: malformed JSON from {url}") from exc
