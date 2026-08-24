"""Unit tests for the ATS adapters (greenhouse, lever, ashby).

No network: httpx is replaced with a fake in every test. Parsing runs against
recorded board samples in tests/fixtures/adapters_*_sample.json (trimmed live
responses from sumologic / levelai / posthog).
"""

from __future__ import annotations

import json
import time as real_time
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from app.ingest import adapters
from app.ingest.adapters import AdapterError, ashby, get_adapter, greenhouse, lever

FIXTURES = Path(__file__).parent / "fixtures"


def load_fixture(name: str):
    return json.loads((FIXTURES / name).read_text())


class FakeResponse:
    def __init__(self, status_code: int = 200, payload=None, invalid_json: bool = False):
        self.status_code = status_code
        self._payload = payload
        self._invalid_json = invalid_json

    def json(self):
        if self._invalid_json:
            raise json.JSONDecodeError("Expecting value", "<html>not json</html>", 0)
        return self._payload


@pytest.fixture(autouse=True)
def isolate_adapters(monkeypatch):
    """Block real HTTP, make throttling instant, reset the rate-limit state."""

    def _blocked(*args, **kwargs):
        raise AssertionError("unit tests must not hit the network — mock httpx.get")

    monkeypatch.setattr(adapters, "httpx", SimpleNamespace(get=_blocked, HTTPError=httpx.HTTPError))
    monkeypatch.setattr(
        adapters, "time", SimpleNamespace(monotonic=real_time.monotonic, sleep=lambda s: None)
    )
    adapters._last_request_at.clear()


def install_response(monkeypatch, response, calls: list | None = None):
    """Point adapters.httpx.get at a canned response (or a raised exception)."""

    def _get(url, **kwargs):
        if calls is not None:
            calls.append((url, kwargs))
        if isinstance(response, Exception):
            raise response
        return response

    monkeypatch.setattr(adapters, "httpx", SimpleNamespace(get=_get, HTTPError=httpx.HTTPError))


# --- package-level -----------------------------------------------------------


def test_get_adapter_returns_each_platform_module():
    for platform, module in (("greenhouse", greenhouse), ("lever", lever), ("ashby", ashby)):
        got = get_adapter(platform)
        assert got is module
        assert got.PLATFORM == platform
        assert callable(got.fetch_all)
        assert callable(got.health_check)


def test_get_adapter_unknown_platform_raises():
    with pytest.raises(AdapterError):
        get_adapter("workday")


def test_fetch_json_sends_user_agent_and_timeout(monkeypatch):
    calls: list = []
    install_response(monkeypatch, FakeResponse(payload={"jobs": []}), calls)
    greenhouse.fetch_all("sumologic")
    url, kwargs = calls[0]
    assert "sumologic" in url
    assert kwargs["timeout"] == 30.0
    assert "resume-to-roles" in kwargs["headers"]["User-Agent"]


def test_fetch_json_non_200_raises(monkeypatch):
    install_response(monkeypatch, FakeResponse(status_code=404, payload={}))
    with pytest.raises(AdapterError):
        greenhouse.fetch_all("gone-board")


def test_fetch_json_malformed_json_raises(monkeypatch):
    install_response(monkeypatch, FakeResponse(invalid_json=True))
    with pytest.raises(AdapterError):
        lever.fetch_all("levelai")


def test_fetch_json_transport_error_raises(monkeypatch):
    install_response(monkeypatch, httpx.ConnectError("connection refused"))
    with pytest.raises(AdapterError):
        ashby.fetch_all("posthog")


def test_throttle_spaces_requests_per_platform(monkeypatch):
    ticks = iter([100.0, 100.2, 101.0, 100.3])
    sleeps: list[float] = []
    monkeypatch.setattr(
        adapters,
        "time",
        SimpleNamespace(monotonic=lambda: next(ticks), sleep=sleeps.append),
    )
    adapters._last_request_at.clear()
    adapters._throttle("greenhouse")  # first request: no wait
    assert sleeps == []
    adapters._throttle("greenhouse")  # 0.2s later: must sleep the remaining 0.8s
    assert sleeps == [pytest.approx(0.8)]
    adapters._throttle("lever")  # other platform is independent: no wait
    assert sleeps == [pytest.approx(0.8)]


# --- greenhouse --------------------------------------------------------------


def test_greenhouse_parses_recorded_sample(monkeypatch):
    fixture = load_fixture("adapters_greenhouse_sample.json")
    install_response(monkeypatch, FakeResponse(payload=fixture))
    jobs = greenhouse.fetch_all("sumologic")
    assert len(jobs) == len(fixture["jobs"]) == 3

    entry = fixture["jobs"][0]
    job = jobs[0]
    assert job.source_job_id == str(entry["id"])
    # absolute_url doubles as source and apply URL
    assert job.source_url == entry["absolute_url"]
    assert job.apply_url == entry["absolute_url"]
    assert job.title == entry["title"].strip()
    # content arrives HTML-escaped and must be unescaped into real HTML
    assert entry["content"].startswith("&lt;")
    assert job.description_html.startswith("<h2>")
    assert "&lt;" not in job.description_html
    assert job.location == entry["location"]["name"]
    assert job.source_updated_at == datetime.fromisoformat(entry["updated_at"])
    assert job.posted_at == datetime.fromisoformat(entry["first_published"])
    assert job.posted_at_precision == "exact"


def test_greenhouse_requests_content_true(monkeypatch):
    calls: list = []
    install_response(monkeypatch, FakeResponse(payload={"jobs": []}), calls)
    greenhouse.fetch_all("sumologic")
    _, kwargs = calls[0]
    assert kwargs["params"] == {"content": "true"}


def test_greenhouse_wrong_top_level_shape_raises(monkeypatch):
    install_response(monkeypatch, FakeResponse(payload={"data": []}))
    with pytest.raises(AdapterError):
        greenhouse.fetch_all("sumologic")
    assert greenhouse.health_check("sumologic") is False


def test_greenhouse_entry_missing_required_field_raises(monkeypatch):
    install_response(monkeypatch, FakeResponse(payload={"jobs": [{"id": 1, "title": "X"}]}))
    with pytest.raises(AdapterError):
        greenhouse.fetch_all("sumologic")


def test_greenhouse_health_check_ok(monkeypatch):
    install_response(monkeypatch, FakeResponse(payload=load_fixture("adapters_greenhouse_sample.json")))
    assert greenhouse.health_check("sumologic") is True


def test_greenhouse_missing_dates_gives_unknown_precision(monkeypatch):
    payload = {"jobs": [{"id": 7, "absolute_url": "https://x/7", "title": "Head of Ops"}]}
    install_response(monkeypatch, FakeResponse(payload=payload))
    job = greenhouse.fetch_all("t")[0]
    assert job.posted_at is None
    assert job.posted_at_precision == "unknown"
    assert job.source_updated_at is None


# --- lever -------------------------------------------------------------------


def test_lever_parses_recorded_sample(monkeypatch):
    fixture = load_fixture("adapters_lever_sample.json")
    install_response(monkeypatch, FakeResponse(payload=fixture))
    jobs = lever.fetch_all("levelai")
    assert len(jobs) == len(fixture) == 3

    posting = fixture[0]
    job = jobs[0]
    assert job.source_job_id == posting["id"]
    # hostedUrl is both the source page and the apply URL
    assert job.source_url == posting["hostedUrl"]
    assert job.apply_url == posting["hostedUrl"]
    assert job.title == posting["text"].strip()
    # description = descriptionPlain + each list's heading + item HTML
    assert posting["descriptionPlain"][:60].strip() in job.description_html
    for lst in posting["lists"]:
        assert lst["text"].strip() in job.description_html
    assert "<li>" in job.description_html
    assert job.location == posting["categories"]["location"]
    assert job.employment_type_raw == posting["categories"]["commitment"]
    # createdAt epoch ms → tz-aware UTC posted_at, precision exact
    expected = datetime.fromtimestamp(posting["createdAt"] / 1000.0, tz=UTC)
    assert job.posted_at == expected
    assert job.posted_at_precision == "exact"
    assert job.source_updated_at is None


def test_lever_requests_json_mode(monkeypatch):
    calls: list = []
    install_response(monkeypatch, FakeResponse(payload=[]), calls)
    lever.fetch_all("levelai")
    url, kwargs = calls[0]
    assert "levelai" in url
    assert kwargs["params"] == {"mode": "json"}


def test_lever_wrong_top_level_shape_raises(monkeypatch):
    # An error payload is a dict, not the expected array of postings.
    install_response(monkeypatch, FakeResponse(payload={"ok": False}))
    with pytest.raises(AdapterError):
        lever.fetch_all("levelai")
    assert lever.health_check("levelai") is False


def test_lever_salary_range_parsed_when_structured(monkeypatch):
    posting = {
        "id": "abc",
        "text": "VP Finance",
        "hostedUrl": "https://jobs.lever.co/x/abc",
        "createdAt": 1752117765086,
        "categories": {"location": "London", "commitment": "Full Time"},
        "descriptionPlain": "Own the finance function.",
        "lists": [],
        "salaryRange": {"min": 150000, "max": 190000, "currency": "GBP", "interval": "per-year-salary"},
    }
    install_response(monkeypatch, FakeResponse(payload=[posting]))
    job = lever.fetch_all("x")[0]
    assert job.comp_min == 150000.0
    assert job.comp_max == 190000.0
    assert job.comp_currency == "GBP"


def test_lever_health_check_ok(monkeypatch):
    install_response(monkeypatch, FakeResponse(payload=load_fixture("adapters_lever_sample.json")))
    assert lever.health_check("levelai") is True


# --- ashby -------------------------------------------------------------------


def test_ashby_parses_recorded_sample(monkeypatch):
    fixture = load_fixture("adapters_ashby_sample.json")
    install_response(monkeypatch, FakeResponse(payload=fixture))
    jobs = ashby.fetch_all("posthog")
    assert len(jobs) == len(fixture["jobs"]) == 3

    entry = fixture["jobs"][0]
    job = jobs[0]
    assert job.source_job_id == entry["id"]
    assert job.source_url == entry["jobUrl"]
    assert job.apply_url == entry["applyUrl"]
    assert job.apply_url != job.source_url  # ashby publishes distinct apply URL
    assert job.title == entry["title"].strip()
    assert job.description_html == entry["descriptionHtml"]
    assert job.location == entry["location"]
    assert job.employment_type_raw == entry["employmentType"]
    assert job.posted_at == datetime.fromisoformat(entry["publishedAt"])
    assert job.posted_at_precision == "exact"
    # the posthog sample publishes no structured compensation
    assert job.comp_min is None and job.comp_max is None and job.comp_currency is None


def test_ashby_requests_include_compensation(monkeypatch):
    calls: list = []
    install_response(monkeypatch, FakeResponse(payload={"apiVersion": "1", "jobs": []}), calls)
    ashby.fetch_all("posthog")
    url, kwargs = calls[0]
    assert "posthog" in url
    assert kwargs["params"] == {"includeCompensation": "true"}


def _ashby_job(**overrides):
    base = {
        "id": "11111111-2222-3333-4444-555555555555",
        "title": "Staff Engineer",
        "jobUrl": "https://jobs.ashbyhq.com/x/1",
        "applyUrl": "https://jobs.ashbyhq.com/x/1/application",
        "descriptionHtml": "<p>Build things.</p>",
        "location": "New York",
        "publishedAt": "2026-08-01T10:00:00.000+00:00",
        "employmentType": "FullTime",
        "isRemote": False,
    }
    base.update(overrides)
    return base


def test_ashby_structured_compensation_parsed(monkeypatch):
    # Shape per Ashby posting API docs: summaryComponents roll-up.
    comp = {
        "compensationTierSummary": "$150K – $200K • Offers Equity",
        "summaryComponents": [
            {
                "compensationType": "Salary",
                "interval": "1 YEAR",
                "currencyCode": "USD",
                "minValue": 150000,
                "maxValue": 200000,
            },
            {"compensationType": "EquityPercentage", "interval": "NONE", "minValue": 0.1},
        ],
        "compensationTiers": [],
    }
    payload = {"apiVersion": "1", "jobs": [_ashby_job(compensation=comp)]}
    install_response(monkeypatch, FakeResponse(payload=payload))
    job = ashby.fetch_all("x")[0]
    assert job.comp_min == 150000.0
    assert job.comp_max == 200000.0
    assert job.comp_currency == "USD"


def test_ashby_compensation_from_tier_components(monkeypatch):
    comp = {
        "summaryComponents": [],
        "compensationTiers": [
            {
                "title": "Tier 1",
                "components": [
                    {
                        "compensationType": "Salary",
                        "interval": "1 YEAR",
                        "currencyCode": "EUR",
                        "minValue": 90000,
                        "maxValue": 120000,
                    }
                ],
            }
        ],
    }
    payload = {"apiVersion": "1", "jobs": [_ashby_job(compensation=comp)]}
    install_response(monkeypatch, FakeResponse(payload=payload))
    job = ashby.fetch_all("x")[0]
    assert (job.comp_min, job.comp_max, job.comp_currency) == (90000.0, 120000.0, "EUR")


def test_ashby_non_yearly_compensation_ignored(monkeypatch):
    # An hourly rate must not be stored as an annual comp band.
    comp = {
        "summaryComponents": [
            {
                "compensationType": "Salary",
                "interval": "1 HOUR",
                "currencyCode": "USD",
                "minValue": 60,
                "maxValue": 80,
            }
        ],
        "compensationTiers": [],
    }
    payload = {"apiVersion": "1", "jobs": [_ashby_job(compensation=comp)]}
    install_response(monkeypatch, FakeResponse(payload=payload))
    job = ashby.fetch_all("x")[0]
    assert job.comp_min is None and job.comp_max is None and job.comp_currency is None


def test_ashby_remote_without_location_surfaces_remote(monkeypatch):
    payload = {"apiVersion": "1", "jobs": [_ashby_job(location=None, isRemote=True)]}
    install_response(monkeypatch, FakeResponse(payload=payload))
    job = ashby.fetch_all("x")[0]
    assert job.location == "Remote"


def test_ashby_wrong_top_level_shape_raises(monkeypatch):
    install_response(monkeypatch, FakeResponse(payload=[]))
    with pytest.raises(AdapterError):
        ashby.fetch_all("posthog")
    assert ashby.health_check("posthog") is False


def test_ashby_health_check_ok(monkeypatch):
    install_response(monkeypatch, FakeResponse(payload=load_fixture("adapters_ashby_sample.json")))
    assert ashby.health_check("posthog") is True
