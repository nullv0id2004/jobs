"""Deterministic normalisation of raw ATS jobs (blueprint §7).

Deterministic transforms only — no LLM, no network, no guessing. Every function
here maps source facts to normalised facts; absent evidence stays None.
"""

from __future__ import annotations

import re
from html import unescape
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from app.models import NormalizedFields, RawJob

# ---------------------------------------------------------------------------
# Builtin city → ISO-3166 alpha-2 country map (blueprint §7: cover the seed
# corpus — major US/IN/GB/DE/CA/AU/SG/NL/FR/PL/UA/JP/BR cities). Keys lowercase.
# ---------------------------------------------------------------------------

CITY_COUNTRY: dict[str, str] = {
    # US
    "new york": "US", "new york city": "US", "nyc": "US", "san francisco": "US",
    "seattle": "US", "austin": "US", "boston": "US", "chicago": "US",
    "los angeles": "US", "denver": "US", "atlanta": "US", "dallas": "US",
    "houston": "US", "miami": "US", "portland": "US", "san diego": "US",
    "san jose": "US", "palo alto": "US", "mountain view": "US", "sunnyvale": "US",
    "washington": "US", "washington dc": "US", "philadelphia": "US",
    "phoenix": "US", "salt lake city": "US", "raleigh": "US",
    "minneapolis": "US", "nashville": "US", "indianapolis": "US",
    # IN
    "bengaluru": "IN", "bangalore": "IN", "mumbai": "IN", "delhi": "IN",
    "new delhi": "IN", "gurgaon": "IN", "gurugram": "IN", "noida": "IN",
    "hyderabad": "IN", "chennai": "IN", "pune": "IN", "kolkata": "IN",
    "ahmedabad": "IN", "jaipur": "IN", "kochi": "IN", "coimbatore": "IN",
    # GB
    "london": "GB", "manchester": "GB", "edinburgh": "GB", "birmingham": "GB",
    "glasgow": "GB", "leeds": "GB", "bristol": "GB", "cambridge": "GB",
    "oxford": "GB", "belfast": "GB",
    # DE
    "berlin": "DE", "munich": "DE", "hamburg": "DE", "frankfurt": "DE",
    "cologne": "DE", "stuttgart": "DE", "dusseldorf": "DE", "düsseldorf": "DE",
    "leipzig": "DE",
    # CA
    "toronto": "CA", "vancouver": "CA", "montreal": "CA", "ottawa": "CA",
    "calgary": "CA", "edmonton": "CA", "waterloo": "CA",
    # AU
    "sydney": "AU", "melbourne": "AU", "brisbane": "AU", "perth": "AU",
    "adelaide": "AU", "canberra": "AU",
    # SG
    "singapore": "SG",
    # NL
    "amsterdam": "NL", "rotterdam": "NL", "utrecht": "NL", "the hague": "NL",
    "eindhoven": "NL",
    # FR
    "paris": "FR", "lyon": "FR", "marseille": "FR", "toulouse": "FR",
    "bordeaux": "FR", "nantes": "FR", "lille": "FR",
    # PL
    "warsaw": "PL", "krakow": "PL", "kraków": "PL", "wroclaw": "PL",
    "wrocław": "PL", "gdansk": "PL", "gdańsk": "PL", "poznan": "PL",
    "poznań": "PL", "katowice": "PL", "lodz": "PL", "łódź": "PL",
    # UA
    "kyiv": "UA", "kiev": "UA", "lviv": "UA", "kharkiv": "UA",
    "odesa": "UA", "odessa": "UA", "dnipro": "UA",
    # JP
    "tokyo": "JP", "osaka": "JP", "kyoto": "JP", "yokohama": "JP",
    "fukuoka": "JP", "nagoya": "JP",
    # BR
    "sao paulo": "BR", "são paulo": "BR", "rio de janeiro": "BR",
    "belo horizonte": "BR", "brasilia": "BR", "brasília": "BR",
    "curitiba": "BR", "porto alegre": "BR", "campinas": "BR",
    "florianopolis": "BR", "florianópolis": "BR",
}

# Country names/codes → ISO-3166 alpha-2. Keys lowercase, dots removed on lookup.
COUNTRY_ALIASES: dict[str, str] = {
    "us": "US", "usa": "US", "united states": "US",
    "united states of america": "US", "america": "US",
    "in": "IN", "india": "IN",
    "gb": "GB", "uk": "GB", "united kingdom": "GB", "great britain": "GB",
    "england": "GB",
    "de": "DE", "germany": "DE", "deutschland": "DE",
    "ca": "CA", "canada": "CA",
    "au": "AU", "australia": "AU",
    "sg": "SG",
    "nl": "NL", "netherlands": "NL", "the netherlands": "NL", "holland": "NL",
    "fr": "FR", "france": "FR",
    "pl": "PL", "poland": "PL",
    "ua": "UA", "ukraine": "UA",
    "jp": "JP", "japan": "JP",
    "br": "BR", "brazil": "BR", "brasil": "BR",
}

# Region names → remote_region values. Country tokens (above) also count.
REGION_ALIASES: dict[str, str] = {
    "emea": "EMEA",
    "apac": "APAC",
    "asia pacific": "APAC",
    "asia-pacific": "APAC",
    "global": "GLOBAL",
    "worldwide": "GLOBAL",
    "anywhere": "GLOBAL",
    "international": "GLOBAL",
    "latam": "LATAM",
    "latin america": "LATAM",
    "americas": "AMERICAS",
}

# ---------------------------------------------------------------------------
# strip_html
# ---------------------------------------------------------------------------

_SCRIPT_STYLE_RE = re.compile(r"<(script|style)\b[^>]*>.*?</\1\s*>", re.IGNORECASE | re.DOTALL)
_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)
_TAG_RE = re.compile(r"<[^>]+>")


def strip_html(html: str) -> str:
    """HTML → plain text: drop script/style blocks (with their content), drop
    comments and tags, unescape entities, collapse all whitespace runs."""
    if not html:
        return ""
    text = _SCRIPT_STYLE_RE.sub(" ", html)
    text = _COMMENT_RE.sub(" ", text)
    text = _TAG_RE.sub(" ", text)
    # Unescape AFTER tag removal so literal "&lt;b&gt;" in the source stays
    # data instead of becoming a tag that then gets stripped.
    text = unescape(text)
    return re.sub(r"\s+", " ", text).strip()


# ---------------------------------------------------------------------------
# Requisition codes (shared by normalize_title and extract_req_id)
# ---------------------------------------------------------------------------

_REQ_CODE_CORE = r"(?:REQ[-_ ]?\d{3,}|JR[-_ ]?\d{4,}|R\d{5,}|\d{6,})"

_TITLE_REQ_PATTERNS = (
    # "(R170782)", "[REQ 20523]", "(job id: 4045796)"
    re.compile(
        r"[(\[{]\s*(?:job\s*)?(?:id|req|ref)?\s*[:#]?\s*" + _REQ_CODE_CORE + r"\s*[)\]}]",
        re.IGNORECASE,
    ),
    # "- JR337715", "| R170782", trailing/inline bare codes
    re.compile(r"[-–—|,:#]?\s*\b" + _REQ_CODE_CORE + r"\b", re.IGNORECASE),
)

_REQ_ID_PATTERNS = (
    re.compile(r"\bREQ[-_]?\d{3,}\b", re.IGNORECASE),
    re.compile(r"\bJR[-_]?\d{4,}\b", re.IGNORECASE),
    re.compile(r"\bR\d{5,}\b", re.IGNORECASE),
    re.compile(r"\d{6,}"),  # long numeric ids (Greenhouse job ids etc.)
)


def extract_req_id(title: str, description: str, url: str) -> str | None:
    """R170782 / REQ20523 / JR337715 / >=6-digit numeric ids, searched in
    title, then description, then URL. None when absent — never guess."""
    for source in (title, description, url):
        if not source:
            continue
        for pattern in _REQ_ID_PATTERNS:
            match = pattern.search(source)
            if match:
                return match.group().upper()
    return None


# ---------------------------------------------------------------------------
# Title normalisation
# ---------------------------------------------------------------------------

_LOCATIONISH_PREFIX_RE = re.compile(
    r"^(remote|hybrid|on-?site|onsite|wfh|work from home|virtual|flexible)\b"
)


def _is_location_like(segment: str) -> bool:
    """True when a title suffix segment reads as a location/work-mode tag
    rather than part of the role name."""
    key = re.sub(r"\s+", " ", segment.strip().lower()).strip(" .")
    if not key:
        return False
    if _LOCATIONISH_PREFIX_RE.match(key):
        return True
    parts = [p.strip(" .") for p in re.split(r"[,/&]|\s[-–—]\s|[–—]", key)]
    parts = [p for p in parts if p]
    if not parts:
        return False
    return all(
        p in CITY_COUNTRY
        or p in COUNTRY_ALIASES
        or p.replace(".", "") in COUNTRY_ALIASES
        or p in REGION_ALIASES
        or _LOCATIONISH_PREFIX_RE.match(p) is not None
        for p in parts
    )


def normalize_title(title: str) -> str:
    """Lowercase; strip req codes and location suffixes; expand sr./mle/swe
    (and a clearly-title pm); collapse whitespace."""
    text = title or ""
    for pattern in _TITLE_REQ_PATTERNS:
        text = pattern.sub(" ", text)
    text = text.lower()

    # Peel trailing location-ish segments: " - Bengaluru", ", London",
    # "(Remote - US)", "| EMEA" — repeatedly, innermost last.
    while True:
        text = text.strip().strip("-–—|,:;").strip()
        paren = re.search(r"\(([^()]*)\)\s*$", text)
        if paren and _is_location_like(paren.group(1)):
            text = text[: paren.start()]
            continue
        suffix = re.search(r"[-–—|,]\s*([^-–—|,()]+)$", text)
        if suffix and _is_location_like(suffix.group(1)):
            text = text[: suffix.start()]
            continue
        break

    # Abbreviations. "sr"/"sr." never matches inside words (so "sre" survives);
    # "pm" only when standalone and not preceded by a digit (times like "3 pm").
    text = re.sub(r"\bsr\b\.?", "senior", text)
    text = re.sub(r"\bmle\b", "machine learning engineer", text)
    text = re.sub(r"\bswe\b", "software engineer", text)
    text = re.sub(r"(?<![0-9])(?<![0-9] )\bpm\b", "product manager", text)

    return re.sub(r"\s+", " ", text).strip()


# ---------------------------------------------------------------------------
# Location parsing
# ---------------------------------------------------------------------------

_REMOTE_RE = re.compile(r"\b(remote|work from home|wfh|fully distributed)\b", re.IGNORECASE)
_WORK_MODE_RE = re.compile(r"^(remote|hybrid|on-?site|onsite|wfh|flexible|virtual)$")

_SEGMENT_SPLIT_RE = re.compile(r"[,;/|()\[\]–—]|\s-\s")
_REGION_SPLIT_RE = re.compile(r"[-–—,;/|()\[\]]")


def _lookup_country_alias(key: str) -> str | None:
    return COUNTRY_ALIASES.get(key) or COUNTRY_ALIASES.get(key.replace(".", ""))


def _extract_remote_region(text: str) -> str | None:
    """'Remote – US' → US, 'Remote (EMEA)' → EMEA, 'Remote, India' → IN,
    bare 'Remote' → None."""
    if not text or not re.search(r"\bremote\b", text, re.IGNORECASE):
        return None
    residue = re.sub(r"\bremote\b", " ", text, flags=re.IGNORECASE)
    for segment in _REGION_SPLIT_RE.split(residue):
        key = re.sub(r"\s+", " ", segment.strip().lower()).strip(" .")
        key = re.sub(r"^(in|within|based in|located in)\s+", "", key)
        key = re.sub(r"\s+only$", "", key)
        if not key:
            continue
        if key in REGION_ALIASES:
            return REGION_ALIASES[key]
        country = _lookup_country_alias(key)
        if country:
            return country
    return None


def parse_location(
    raw: RawJob,
) -> tuple[str | None, str | None, bool, str | None]:
    """(city, ISO country, is_remote, remote_region). Remote is detected from
    both title and location; remote_region only where the source stated it."""
    location = (raw.location or "").strip()
    title = raw.title or ""

    is_remote = bool(_REMOTE_RE.search(location)) or bool(_REMOTE_RE.search(title))
    remote_region = None
    if is_remote:
        remote_region = _extract_remote_region(location) or _extract_remote_region(title)

    city: str | None = None
    country: str | None = None
    alias_country: str | None = None
    for segment in _SEGMENT_SPLIT_RE.split(location):
        display = re.sub(r"\s+", " ", segment.strip())
        key = display.lower().strip(" .")
        if not key or _WORK_MODE_RE.match(key):
            continue
        if key in CITY_COUNTRY and city is None:
            city = display
            country = CITY_COUNTRY[key]
        elif alias_country is None:
            alias_country = _lookup_country_alias(key)
    if country is None:
        country = alias_country

    return city, country, is_remote, remote_region


# ---------------------------------------------------------------------------
# Apply-URL normalisation
# ---------------------------------------------------------------------------

_TRACKING_PARAMS = frozenset({"gh_src", "ref", "src"})


def normalize_apply_url(url: str) -> str:
    """Strip utm_*, gh_src, ref, src params and the trailing slash; preserve
    every other param (in order) and the fragment."""
    if not url:
        return url
    parts = urlsplit(url.strip())
    kept = [
        (key, value)
        for key, value in parse_qsl(parts.query, keep_blank_values=True)
        if not key.lower().startswith("utm_") and key.lower() not in _TRACKING_PARAMS
    ]
    return urlunsplit(
        (parts.scheme, parts.netloc, parts.path.rstrip("/"), urlencode(kept), parts.fragment)
    )


# ---------------------------------------------------------------------------
# Employment type
# ---------------------------------------------------------------------------

_INTERN_TITLE_RE = re.compile(
    r"\b(intern|interns|internship|internships|trainee|apprentice|apprenticeship|co-?op)\b",
    re.IGNORECASE,
)

_EMPLOYMENT_MAP: dict[str, str] = {
    "full-time": "full_time", "full time": "full_time", "fulltime": "full_time",
    "full_time": "full_time", "permanent": "full_time", "regular": "full_time",
    "ft": "full_time", "fte": "full_time",
    "part-time": "part_time", "part time": "part_time", "parttime": "part_time",
    "part_time": "part_time", "pt": "part_time",
    "contract": "contract", "contractor": "contract", "temporary": "contract",
    "temp": "contract", "fixed-term": "contract", "fixed term": "contract",
    "contract-to-hire": "contract", "freelance": "contract",
    "intern": "internship", "internship": "internship", "co-op": "internship",
    "coop": "internship", "apprenticeship": "internship", "apprentice": "internship",
    "trainee": "internship",
}


def map_employment_type(raw_value: str | None, title: str) -> str | None:
    """Map to full_time/contract/part_time/internship; None when unmappable.
    A clearly-internship title wins over the raw value (mislabels are common
    and internships are rejected downstream)."""
    if title and _INTERN_TITLE_RE.search(title):
        return "internship"
    if not raw_value:
        return None
    key = re.sub(r"\s+", " ", raw_value.strip().lower())
    mapped = _EMPLOYMENT_MAP.get(key)
    if mapped:
        return mapped
    return _EMPLOYMENT_MAP.get(re.sub(r"[\s_-]+", " ", key))


# ---------------------------------------------------------------------------
# Top-level
# ---------------------------------------------------------------------------


def normalize(raw: RawJob) -> NormalizedFields:
    """RawJob → NormalizedFields. Deterministic transforms only (§7);
    compensation passes through untouched — never inferred."""
    description_text = strip_html(raw.description_html)
    city, country, is_remote, remote_region = parse_location(raw)
    return NormalizedFields(
        title_normalized=normalize_title(raw.title),
        description_text=description_text,
        location_city=city,
        location_country=country,
        is_remote=is_remote,
        remote_region=remote_region,
        employment_type=map_employment_type(raw.employment_type_raw, raw.title),
        apply_url_normalized=normalize_apply_url(raw.apply_url),
        external_req_id=extract_req_id(raw.title, description_text, raw.source_url),
        comp_min=raw.comp_min,
        comp_max=raw.comp_max,
        comp_currency=raw.comp_currency,
    )
