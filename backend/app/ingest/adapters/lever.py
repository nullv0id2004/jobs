"""Lever public postings adapter (blueprint §6.2).

Endpoint returns a bare JSON array of postings. `hostedUrl` is the apply URL;
the description is `descriptionPlain` plus the text of each entry in `lists`;
`createdAt` is epoch milliseconds.
"""

from __future__ import annotations

from datetime import UTC, datetime

from app.ingest.adapters import AdapterError, fetch_json
from app.models import RawJob

PLATFORM = "lever"
BOARD_URL = "https://api.lever.co/v0/postings/{token}"


def _fetch_board(token: str) -> list[dict]:
    data = fetch_json(PLATFORM, BOARD_URL.format(token=token), params={"mode": "json"})
    # A valid board is always a JSON array; a dict here is an error payload.
    if not isinstance(data, list):
        raise AdapterError("lever: response is not the expected JSON array of postings")
    return data


def _compose_description(posting: dict) -> str:
    """descriptionPlain followed by each list's heading + item HTML.

    List `content` is raw <li> HTML; the normaliser strips HTML downstream, so
    appending it verbatim keeps every list item's text in the stored description.
    """
    parts: list[str] = []
    plain = posting.get("descriptionPlain")
    if isinstance(plain, str) and plain.strip():
        parts.append(plain.strip())
    lists = posting.get("lists")
    if isinstance(lists, list):
        for lst in lists:
            if not isinstance(lst, dict):
                continue
            heading = lst.get("text") if isinstance(lst.get("text"), str) else ""
            content = lst.get("content") if isinstance(lst.get("content"), str) else ""
            block = "\n".join(s for s in (heading.strip(), content.strip()) if s)
            if block:
                parts.append(block)
    return "\n\n".join(parts)


def _parse_created_at(value) -> datetime | None:
    # Epoch milliseconds, e.g. 1752117765086.
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        return datetime.fromtimestamp(value / 1000.0, tz=UTC)
    except (OverflowError, OSError, ValueError):
        return None


def _parse_salary_range(posting: dict) -> tuple[float | None, float | None, str | None]:
    # Present on a minority of boards; only stored when structured (never inferred).
    rng = posting.get("salaryRange")
    if not isinstance(rng, dict):
        return None, None, None
    low, high, currency = rng.get("min"), rng.get("max"), rng.get("currency")
    comp_min = float(low) if isinstance(low, (int, float)) and not isinstance(low, bool) else None
    comp_max = float(high) if isinstance(high, (int, float)) and not isinstance(high, bool) else None
    if comp_min is None and comp_max is None:
        return None, None, None
    return comp_min, comp_max, currency if isinstance(currency, str) else None


def _parse_posting(posting) -> RawJob:
    try:
        job_id = posting["id"]
        hosted_url = posting["hostedUrl"]
        title = posting["text"]
    except (KeyError, TypeError) as exc:
        raise AdapterError(f"lever: posting missing required field ({exc!r})") from exc
    if not isinstance(hosted_url, str) or not hosted_url or not isinstance(title, str) or not title.strip():
        raise AdapterError(f"lever: posting {job_id!r} has malformed hostedUrl/text")

    categories = posting.get("categories")
    categories = categories if isinstance(categories, dict) else {}
    location = categories.get("location")
    if not (isinstance(location, str) and location.strip()):
        all_locations = categories.get("allLocations")
        first = all_locations[0] if isinstance(all_locations, list) and all_locations else None
        location = first if isinstance(first, str) and first.strip() else None
    else:
        location = location.strip()

    commitment = categories.get("commitment")
    posted_at = _parse_created_at(posting.get("createdAt"))
    comp_min, comp_max, comp_currency = _parse_salary_range(posting)

    return RawJob(
        source_job_id=str(job_id),
        source_url=hosted_url,
        apply_url=hosted_url,  # contract: hostedUrl is the apply URL
        title=title.strip(),
        description_html=_compose_description(posting),
        location=location,
        posted_at=posted_at,
        posted_at_precision="exact" if posted_at else "unknown",
        source_updated_at=None,  # Lever's public API exposes no update timestamp
        employment_type_raw=commitment if isinstance(commitment, str) and commitment.strip() else None,
        comp_min=comp_min,
        comp_max=comp_max,
        comp_currency=comp_currency,
    )


def fetch_all(token: str) -> list[RawJob]:
    return [_parse_posting(posting) for posting in _fetch_board(token)]


def health_check(token: str) -> bool:
    try:
        _fetch_board(token)
    except AdapterError:
        return False
    return True
