"""Ashby public job-board adapter (blueprint §6.2).

Endpoint returns {"apiVersion": "1", "jobs": [...]}. `includeCompensation=true`
adds a `compensation` object where the company publishes salary bands; comp is
parsed only when present AND structured — never inferred from free text.
"""

from __future__ import annotations

from datetime import datetime

from app.ingest.adapters import AdapterError, fetch_json
from app.models import RawJob

PLATFORM = "ashby"
BOARD_URL = "https://api.ashbyhq.com/posting-api/job-board/{token}"


def _fetch_board(token: str) -> list[dict]:
    data = fetch_json(
        PLATFORM, BOARD_URL.format(token=token), params={"includeCompensation": "true"}
    )
    if not isinstance(data, dict) or not isinstance(data.get("jobs"), list):
        raise AdapterError("ashby: response missing expected top-level 'jobs' list")
    return data["jobs"]


def _parse_timestamp(value) -> datetime | None:
    # Ashby publishes ISO 8601 with millis + offset, e.g. "2026-06-12T09:30:02.890+00:00".
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def _number(value) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _parse_compensation(comp) -> tuple[float | None, float | None, str | None]:
    """Extract an annual salary band from Ashby's structured compensation object.

    Looks at summaryComponents first (the board-wide roll-up), then each tier's
    components. Only 'Salary' components with a yearly interval qualify — an
    hourly or monthly rate stored as comp_min would poison downstream seniority
    thresholds, which assume annual figures.
    """
    if not isinstance(comp, dict):
        return None, None, None

    components: list[dict] = []
    summary = comp.get("summaryComponents")
    if isinstance(summary, list):
        components.extend(c for c in summary if isinstance(c, dict))
    tiers = comp.get("compensationTiers")
    if isinstance(tiers, list):
        for tier in tiers:
            if isinstance(tier, dict) and isinstance(tier.get("components"), list):
                components.extend(c for c in tier["components"] if isinstance(c, dict))

    for component in components:
        comp_type = component.get("compensationType")
        if not (isinstance(comp_type, str) and comp_type.strip().lower() == "salary"):
            continue
        interval = component.get("interval")
        if isinstance(interval, str) and "year" not in interval.lower():
            continue
        comp_min = _number(component.get("minValue"))
        comp_max = _number(component.get("maxValue"))
        if comp_min is None and comp_max is None:
            continue
        currency = component.get("currencyCode")
        return comp_min, comp_max, currency if isinstance(currency, str) else None
    return None, None, None


def _parse_job(entry) -> RawJob:
    try:
        job_id = entry["id"]
        job_url = entry["jobUrl"]
        title = entry["title"]
    except (KeyError, TypeError) as exc:
        raise AdapterError(f"ashby: job entry missing required field ({exc!r})") from exc
    if not isinstance(job_url, str) or not job_url or not isinstance(title, str) or not title.strip():
        raise AdapterError(f"ashby: job {job_id!r} has malformed jobUrl/title")

    apply_url = entry.get("applyUrl")
    if not (isinstance(apply_url, str) and apply_url):
        apply_url = job_url

    description = entry.get("descriptionHtml")
    if not isinstance(description, str):
        plain = entry.get("descriptionPlain")
        description = plain if isinstance(plain, str) else ""

    location = entry.get("location")
    location = location.strip() if isinstance(location, str) and location.strip() else None
    # isRemote is a source fact with no RawJob field of its own; when the board
    # gives no location string at all, surface it so the normaliser can detect it.
    if location is None and entry.get("isRemote") is True:
        location = "Remote"

    posted_at = _parse_timestamp(entry.get("publishedAt"))
    employment = entry.get("employmentType")
    comp_min, comp_max, comp_currency = _parse_compensation(entry.get("compensation"))

    return RawJob(
        source_job_id=str(job_id),
        source_url=job_url,
        apply_url=apply_url,
        title=title.strip(),
        description_html=description,
        location=location,
        posted_at=posted_at,
        posted_at_precision="exact" if posted_at else "unknown",
        source_updated_at=None,  # Ashby's posting API exposes no update timestamp
        employment_type_raw=employment if isinstance(employment, str) and employment.strip() else None,
        comp_min=comp_min,
        comp_max=comp_max,
        comp_currency=comp_currency,
    )


def fetch_all(token: str) -> list[RawJob]:
    return [_parse_job(entry) for entry in _fetch_board(token)]


def health_check(token: str) -> bool:
    try:
        _fetch_board(token)
    except AdapterError:
        return False
    return True
