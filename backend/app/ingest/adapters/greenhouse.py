"""Greenhouse public job-board adapter (blueprint §6.2).

Endpoint returns {"jobs": [...], "meta": {...}}; `content=true` is required or the
API omits descriptions entirely. The `content` field is HTML-escaped HTML.
"""

from __future__ import annotations

import html
from datetime import datetime

from app.ingest.adapters import AdapterError, fetch_json
from app.models import RawJob

PLATFORM = "greenhouse"
BOARD_URL = "https://boards-api.greenhouse.io/v1/boards/{token}/jobs"


def _fetch_board(token: str) -> list[dict]:
    data = fetch_json(PLATFORM, BOARD_URL.format(token=token), params={"content": "true"})
    if not isinstance(data, dict) or not isinstance(data.get("jobs"), list):
        raise AdapterError("greenhouse: response missing expected top-level 'jobs' list")
    return data["jobs"]


def _parse_timestamp(value) -> datetime | None:
    # Greenhouse timestamps look like "2026-07-28T05:20:43-04:00" (ISO 8601 with offset).
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def _employment_type_from_metadata(entry: dict) -> str | None:
    # Greenhouse has no first-class employment-type field; some boards publish it
    # as a metadata entry named "Employment Type".
    metadata = entry.get("metadata")
    if not isinstance(metadata, list):
        return None
    for meta in metadata:
        if (
            isinstance(meta, dict)
            and isinstance(meta.get("name"), str)
            and meta["name"].strip().lower() == "employment type"
            and isinstance(meta.get("value"), str)
            and meta["value"].strip()
        ):
            return meta["value"].strip()
    return None


def _parse_job(entry) -> RawJob:
    try:
        job_id = entry["id"]
        url = entry["absolute_url"]
        title = entry["title"]
    except (KeyError, TypeError) as exc:
        raise AdapterError(f"greenhouse: job entry missing required field ({exc!r})") from exc
    if not isinstance(url, str) or not url or not isinstance(title, str) or not title.strip():
        raise AdapterError(f"greenhouse: job {job_id!r} has malformed absolute_url/title")

    # The API double-escapes the HTML body; unescape before storing.
    content = entry.get("content")
    description = html.unescape(content) if isinstance(content, str) else ""

    location = None
    loc = entry.get("location")
    if isinstance(loc, dict) and isinstance(loc.get("name"), str) and loc["name"].strip():
        location = loc["name"].strip()

    updated_at = _parse_timestamp(entry.get("updated_at"))
    # first_published is the true posting timestamp when present; updated_at is the
    # blueprint's documented date field and serves as the fallback.
    posted_at = _parse_timestamp(entry.get("first_published")) or updated_at

    return RawJob(
        source_job_id=str(job_id),
        source_url=url,  # absolute_url doubles as source page and apply URL
        apply_url=url,
        title=title.strip(),
        description_html=description,
        location=location,
        posted_at=posted_at,
        posted_at_precision="exact" if posted_at else "unknown",
        source_updated_at=updated_at,
        employment_type_raw=_employment_type_from_metadata(entry) if isinstance(entry, dict) else None,
    )


def fetch_all(token: str) -> list[RawJob]:
    return [_parse_job(entry) for entry in _fetch_board(token)]


def health_check(token: str) -> bool:
    try:
        _fetch_board(token)
    except AdapterError:
        return False
    return True
