"""Table-driven unit tests for app.ingest.normalize — pure deterministic
transforms; no network, no DB, no LLM."""

from __future__ import annotations

import pytest

from app.ingest.normalize import (
    extract_req_id,
    map_employment_type,
    normalize,
    normalize_apply_url,
    normalize_title,
    parse_location,
    strip_html,
)
from app.models import RawJob


def _raw(
    title: str = "Engineer",
    location: str | None = None,
    **overrides,
) -> RawJob:
    defaults = {
        "source_job_id": "1",
        "source_url": "https://example.com/careers/1",
        "apply_url": "https://example.com/careers/1/apply",
        "title": title,
        "description_html": "",
        "location": location,
    }
    defaults.update(overrides)
    return RawJob(**defaults)


class TestStripHtml:
    @pytest.mark.parametrize(
        ("html", "expected"),
        [
            ("<p>Hello <b>world</b></p>", "Hello world"),
            ("line1<br>line2", "line1 line2"),
            ("<ul><li>one</li><li>two</li></ul>", "one two"),
            ("no markup at all", "no markup at all"),
            ("", ""),
            # entities
            ("Fish &amp; Chips", "Fish & Chips"),
            ("A&nbsp;B", "A B"),
            ("7&plus; years", "7+ years"),
            # script/style removed WITH their content
            ("<style>.x{color:red}</style><p>Body</p>", "Body"),
            ("<p>Body</p><script>alert('x')</script>", "Body"),
            ('<script type="text/javascript">var a = 1;</script>keep', "keep"),
            # comments removed
            ("<!-- hidden -->visible", "visible"),
            # whitespace collapse
            ("A\n\n   B\tC", "A B C"),
            ("<div>  spaced   out  </div>", "spaced out"),
        ],
    )
    def test_table(self, html, expected):
        assert strip_html(html) == expected

    def test_escaped_markup_stays_data(self):
        # literal "&lt;script&gt;" in the source is text, not a tag
        assert strip_html("&lt;script&gt; is a word") == "<script> is a word"


class TestNormalizeTitle:
    @pytest.mark.parametrize(
        ("title", "expected"),
        [
            # lowercase + whitespace collapse
            ("Software   Engineer", "software engineer"),
            ("  Staff  Engineer  ", "staff engineer"),
            # abbreviation expansion
            ("Sr. Software Engineer", "senior software engineer"),
            ("Sr Engineer", "senior engineer"),
            ("Senior MLE", "senior machine learning engineer"),
            ("MLE, Recommendations", "machine learning engineer, recommendations"),
            ("Senior SWE", "senior software engineer"),
            ("PM - Growth", "product manager - growth"),
            ("Senior PM, Payments", "senior product manager, payments"),
            # "sre" must not become "seniore"
            ("SRE Manager", "sre manager"),
            # req codes stripped
            ("Senior Engineer (R170782)", "senior engineer"),
            ("Data Scientist REQ20523", "data scientist"),
            ("Backend Developer - JR337715", "backend developer"),
            ("Product Manager (4045796)", "product manager"),
            ("Engineer [REQ 20523]", "engineer"),
            # short numerics are NOT req codes
            ("Engineer II 12345", "engineer ii 12345"),
            # location suffixes stripped
            ("Staff Engineer - Bengaluru", "staff engineer"),
            ("Senior Analyst, London", "senior analyst"),
            ("Principal Engineer – Remote", "principal engineer"),
            ("Backend Engineer (Bengaluru)", "backend engineer"),
            ("Engineering Manager (Remote - US)", "engineering manager"),
            ("Sales Director - Bengaluru, India", "sales director"),
            # non-location suffixes kept
            ("Engineering Manager - Platform", "engineering manager - platform"),
            ("Director, Product Marketing", "director, product marketing"),
            # combined
            ("Sr. Staff Engineer - Bengaluru (R170782)", "senior staff engineer"),
            ("", ""),
        ],
    )
    def test_table(self, title, expected):
        assert normalize_title(title) == expected


class TestParseLocation:
    @pytest.mark.parametrize(
        ("title", "location", "expected"),
        [
            # city → ISO country
            ("Engineer", "Bengaluru, Karnataka, India", ("Bengaluru", "IN", False, None)),
            ("Engineer", "San Francisco, CA", ("San Francisco", "US", False, None)),
            ("Engineer", "London", ("London", "GB", False, None)),
            ("Engineer", "Berlin, Germany", ("Berlin", "DE", False, None)),
            ("Engineer", "Toronto, ON", ("Toronto", "CA", False, None)),
            ("Engineer", "Sydney", ("Sydney", "AU", False, None)),
            ("Engineer", "Singapore", ("Singapore", "SG", False, None)),
            ("Engineer", "Amsterdam", ("Amsterdam", "NL", False, None)),
            ("Engineer", "Paris, France", ("Paris", "FR", False, None)),
            ("Engineer", "Warsaw", ("Warsaw", "PL", False, None)),
            ("Engineer", "Kyiv", ("Kyiv", "UA", False, None)),
            ("Engineer", "Tokyo", ("Tokyo", "JP", False, None)),
            ("Engineer", "São Paulo, Brazil", ("São Paulo", "BR", False, None)),
            # country only
            ("Engineer", "India", (None, "IN", False, None)),
            ("Engineer", "United Kingdom", (None, "GB", False, None)),
            # remote regions
            ("Engineer", "Remote – US", (None, "US", True, "US")),
            ("Engineer", "Remote - US", (None, "US", True, "US")),
            ("Engineer", "Remote (EMEA)", (None, None, True, "EMEA")),
            ("Engineer", "Remote, India", (None, "IN", True, "IN")),
            ("Engineer", "Remote - Anywhere", (None, None, True, "GLOBAL")),
            ("Engineer", "Remote (APAC)", (None, None, True, "APAC")),
            ("Engineer", "REMOTE - United States", (None, "US", True, "US")),
            # bare remote → region None
            ("Engineer", "Remote", (None, None, True, None)),
            # remote detected from the title
            ("Staff Engineer (Remote)", None, (None, None, True, None)),
            ("Engineer - Remote APAC", None, (None, None, True, "APAC")),
            # remote + city
            ("Engineer", "Remote - New York", ("New York", "US", True, None)),
            # nothing known
            ("Engineer", None, (None, None, False, None)),
            ("Engineer", "", (None, None, False, None)),
            ("Engineer", "Springfield", (None, None, False, None)),
        ],
    )
    def test_table(self, title, location, expected):
        assert parse_location(_raw(title=title, location=location)) == expected

    def test_city_wins_over_state_code_collision(self):
        # "CA" is California here, not Canada: the city hit decides the country
        city, country, _is_remote, _region = parse_location(
            _raw(location="San Francisco, CA")
        )
        assert (city, country) == ("San Francisco", "US")


class TestNormalizeApplyUrl:
    @pytest.mark.parametrize(
        ("url", "expected"),
        [
            (
                "https://boards.greenhouse.io/acme/jobs/123?gh_src=abc&utm_source=li",
                "https://boards.greenhouse.io/acme/jobs/123",
            ),
            # other params preserved, in order
            (
                "https://x.com/j?id=42&utm_campaign=z&lang=en",
                "https://x.com/j?id=42&lang=en",
            ),
            ("https://x.com/j?ref=tw&src=feed&token=a", "https://x.com/j?token=a"),
            # case-insensitive tracking keys
            ("https://x.com/j?UTM_Source=x&Ref=y&keep=1", "https://x.com/j?keep=1"),
            # trailing slash stripped
            ("https://x.com/jobs/123/", "https://x.com/jobs/123"),
            ("https://x.com/", "https://x.com"),
            ("https://x.com/jobs/?a=1", "https://x.com/jobs?a=1"),
            # untouched URLs round-trip
            (
                "https://jobs.lever.co/acme/8a51fc4a-1111-2222-3333-444455556666",
                "https://jobs.lever.co/acme/8a51fc4a-1111-2222-3333-444455556666",
            ),
            ("https://x.com/j?gh_jid=4045796", "https://x.com/j?gh_jid=4045796"),
        ],
    )
    def test_table(self, url, expected):
        assert normalize_apply_url(url) == expected


class TestExtractReqId:
    @pytest.mark.parametrize(
        ("title", "description", "url", "expected"),
        [
            ("Senior Engineer (R170782)", "", "", "R170782"),
            ("", "Requisition REQ20523 — apply below", "", "REQ20523"),
            ("", "", "https://x.com/careers/JR337715", "JR337715"),
            ("", "", "https://boards.greenhouse.io/acme/jobs/4045796", "4045796"),
            # lowercase source → uppercased id
            ("", "", "https://x.com/careers/jr337715", "JR337715"),
            # title wins over URL
            ("Engineer R555555", "", "https://x.com/jobs/999999", "R555555"),
            # lettered patterns win over bare numerics within a source
            ("Engineer REQ777 at building 123456", "", "", "REQ777"),
            # absent → None, never guessed
            ("Senior Engineer", "Requires 5+ years of experience", "https://x.com/jobs/apply", None),
            ("", "", "", None),
            # short numerics are not ids
            ("Engineer II 12345", "Level 4 team", "https://x.com/j/54321", None),
        ],
    )
    def test_table(self, title, description, url, expected):
        assert extract_req_id(title, description, url) == expected


class TestMapEmploymentType:
    @pytest.mark.parametrize(
        ("raw_value", "title", "expected"),
        [
            ("Full-time", "Engineer", "full_time"),
            ("FULL_TIME", "Engineer", "full_time"),
            ("FullTime", "Engineer", "full_time"),
            ("Permanent", "Engineer", "full_time"),
            ("Part-time", "Engineer", "part_time"),
            ("part time", "Engineer", "part_time"),
            ("Contract", "Engineer", "contract"),
            ("Temporary", "Engineer", "contract"),
            ("Fixed-term", "Engineer", "contract"),
            ("Intern", "Engineer", "internship"),
            ("Internship", "Engineer", "internship"),
            # internship detectable from the title alone
            (None, "Software Engineering Intern", "internship"),
            (None, "Marketing Internship (Summer)", "internship"),
            (None, "Legal Trainee", "internship"),
            # title evidence wins over a mislabeled raw value
            ("Full-time", "Data Science Intern", "internship"),
            # "international" must not read as intern
            (None, "International Sales Director", None),
            # unknown / absent → None, never guessed
            ("Exempt", "Engineer", None),
            (None, "Senior Engineer", None),
            ("", "Engineer", None),
        ],
    )
    def test_table(self, raw_value, title, expected):
        assert map_employment_type(raw_value, title) == expected


class TestNormalize:
    def test_end_to_end_office_job(self):
        raw = _raw(
            title="Sr. Staff Engineer - Bengaluru (R170782)",
            location="Bengaluru, Karnataka, India",
            source_job_id="4045796",
            source_url="https://boards.greenhouse.io/acme/jobs/4045796",
            apply_url="https://boards.greenhouse.io/acme/jobs/4045796?gh_src=abc&utm_source=linkedin",
            description_html="<p>Lead the <b>platform</b> team.</p><script>track()</script>",
            employment_type_raw="Full-time",
            comp_min=5000000.0,
            comp_max=8000000.0,
            comp_currency="INR",
        )
        fields = normalize(raw)
        assert fields.title_normalized == "senior staff engineer"
        assert fields.description_text == "Lead the platform team."
        assert fields.location_city == "Bengaluru"
        assert fields.location_country == "IN"
        assert fields.is_remote is False
        assert fields.remote_region is None
        assert fields.employment_type == "full_time"
        assert (
            fields.apply_url_normalized
            == "https://boards.greenhouse.io/acme/jobs/4045796"
        )
        # req code in the title wins over the numeric id in the URL
        assert fields.external_req_id == "R170782"
        # compensation passes through untouched
        assert fields.comp_min == 5000000.0
        assert fields.comp_max == 8000000.0
        assert fields.comp_currency == "INR"

    def test_end_to_end_remote_job(self):
        raw = _raw(
            title="Principal Product Manager",
            location="Remote (EMEA)",
            source_url="https://jobs.lever.co/acme/abc-def",
            apply_url="https://jobs.lever.co/acme/abc-def/apply",
            description_html="Own the roadmap.",
        )
        fields = normalize(raw)
        assert fields.title_normalized == "principal product manager"
        assert fields.is_remote is True
        assert fields.remote_region == "EMEA"
        assert fields.location_city is None
        assert fields.location_country is None
        assert fields.employment_type is None
        assert fields.external_req_id is None
