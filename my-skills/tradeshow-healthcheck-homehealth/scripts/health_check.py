"""
Trade Show Online Health Check - Home Health Edition

Fast (60-90 second) online presence audit for a Medicare-certified home
health agency. Designed for live use at home health industry conventions
or for cold-outreach prep. Prints results to terminal as each check
completes, then generates a branded one-page Senior Care Marketing Max
PDF.

Home health is distinct from non-medical home care and from hospice. The
revenue model is referral-source-driven (hospitals, SNFs, physicians,
discharge planners) with families also intaking after discharge or new
diagnoses. Search intent splits across "home health [city]" (general),
"home health agency [city]" (deliberate / referral-source), and
"medicare home health [city]" (highest-intent, payer-sophisticated).

Runs all checks in parallel:
  1. Google Reviews + top competitor (Google Places API)
  2. Google 3-Pack from each user-supplied city, plus the medicare-home-
     health 3-pack from the home city
  3. SEO organic ranking from each city ("home health [city]" and "home
     health agency [city]") plus medicare home health from the home city
  4. Website audit (10 HH-specific checks)
  5. Reviews snapshot (Google from Places, FB/Yelp via search)
  6. Competitor ads check from each bucket's SERP HTML

Usage:
    python health_check.py "Bayada Home Health Care" "Philadelphia" "PA" ["Camden"] ["King of Prussia"]

Required: business, home_city, state. Second/third cities are optional
but encouraged.
"""

import argparse
import functools
import datetime
import json
import os
import re
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import requests

# Force UTF-8 on stdout/stderr.
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

# Local
SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))
import website_audit  # noqa: E402
import map_identity  # noqa: E402  (which map card is the prospect)
import organic_names  # noqa: E402  (real names in the organic Top 3)
import site_reader  # noqa: E402
import listing_confirm  # noqa: E402  (the rep confirms the business's own listing)
import ads_words  # noqa: E402  (what the sheet may say about their ads)
import ads_records  # noqa: E402  (Google's ad records for their website, Welton 2026-10-22)
import measured  # noqa: E402  (nothing may rest on a failed search or lookup)
import name_matcher  # noqa: E402


PLACES_API_URL = "https://places.googleapis.com/v1/places:searchText"
GEOCODE_API_URL = "https://maps.googleapis.com/maps/api/geocode/json"

PLACES_FIELD_MASK = (
    "places.displayName,"
    "places.formattedAddress,"
    "places.rating,"
    "places.userRatingCount,"
    "places.businessStatus,"
    "places.websiteUri,"
    "places.googleMapsUri"
)

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/120.0.0.0 Safari/537.36"
)


# ----------------------------- home health vs directory filter -----------------------------

# Medicare Care Compare (medicare.gov), HH-rating aggregators, and senior-
# living lead-gen sites dominate HH SERPs the way Find A Grave dominated
# cemetery SERPs. Filter aggressively.
DIRECTORY_DOMAINS = {
    # CMS / federal directories - these always rank near the top for HH
    "medicare.gov", "hospitalcompare.cms.gov", "cms.gov",
    "homehealthcompare.hhs.gov", "homehealthratings.org",
    "hhs.gov", "va.gov", "ssa.gov", "cdc.gov", "nih.gov",
    # Senior care lead-gen / aggregators (huge for HH)
    "caring.com", "agingcare.com", "aplaceformom.com", "a-place-for-mom.com",
    "payingforseniorcare.com", "seniorliving.org", "seniorhomes.com",
    "senioradvisor.com", "helpadvisor.com", "seniorcare.com",
    "assistedliving.org", "aging.com",
    # Healthcare-specific aggregators
    "healthgrades.com", "vitals.com", "ratemds.com", "zocdoc.com",
    "wellness.com",
    # Health information sites
    "healthline.com", "webmd.com", "mayoclinic.org", "verywellhealth.com",
    "everydayhealth.com", "health.com",
    # Advocacy / nonprofit info
    "aarp.org", "ncoa.org", "alz.org", "alzheimers.org",
    # Review aggregators / business directories
    "yelp.com", "bbb.org", "yellowpages.com", "whitepages.com", "manta.com",
    "expertise.com", "threebestrated.com", "angi.com", "angieslist.com",
    "thumbtack.com", "homeadvisor.com", "consumeraffairs.com", "trustpilot.com",
    "tripadvisor.com",
    # Obit / death-care aggregators (occasionally bleed into HH)
    "legacy.com", "tributes.com", "ever-loved.com",
    # Social and Q&A
    "facebook.com", "linkedin.com", "youtube.com", "instagram.com",
    "twitter.com", "x.com", "reddit.com", "quora.com", "nextdoor.com",
    "pinterest.com", "tiktok.com",
    # Job boards
    "indeed.com", "glassdoor.com", "ziprecruiter.com", "monster.com",
    "careerbuilder.com",
    # Reference / encyclopedia
    "wikipedia.org",
}

# Title patterns that indicate informational / blog / listicle / how-to
# content rather than an actual home health agency homepage.
INFO_TITLE_PATTERNS = [
    r"^how\s",
    r"^what\s",
    r"^why\s",
    r"^when\s",
    r"^where\s",
    r"^which\s",
    r"\bwhat is\b",
    r"\bwhat are\b",
    r"\bvs\.?\s",
    r"\s\bvs\b\s",
    r"\bcost of\b",
    r"\bcost in\b",
    r"\bhow much\b",
    r"\bguide to\b",
    r"\bguide\s*$",
    r"\bexplained\b",
    r"\bdifference between\b",
    r"\b\d{4}\s+(income|asset|guide|update|rates?|medicare)",
    r"\bchecklist\b",
    r"\bfaq\b",
    r"\bdefinition\b",
    r"\bbenefits of\b",
    r"\btypes of\b",
    # Listicles
    r"\btop\s+\d+\b",
    r"\bbest\s+\d+\b",
    r"\b\d+\s+best\b",
    r"\bthe\s+best\s+\d+",
    r"^the\s+\d+\s+best\b",
    r"\bbest\s+(home\s+health|home-health|medicare)\b",
    r"\bbest of\b",
    r"\breviews?\s+of\b",
    r"^top\s+(home\s+health|home-health|medicare)",
    r"^best\s+(home\s+health|home-health|medicare)",
    r"\bhome\s*health\s+(agencies|services|providers)\s+in\b",
    # Care Compare style listicles
    r"\bcare\s+compare\b",
    r"\bcompare\s+home\s+health\b",
]


# Generic vocabulary that doesn't identify a real agency brand.
GENERIC_TITLE_WORDS = {
    "home", "health", "homehealth", "medicare", "medical", "nursing",
    "care", "agency", "agencies", "services", "service", "skilled",
    "family", "patient", "patients", "and", "of", "the", "in", "for",
    "with", "best", "trusted", "your", "our", "professional", "quality",
    "premier", "co", "inc", "llc",
    "wa", "ca", "az", "fl", "tx", "ny", "co", "nv",
}



# Debug tracing is OFF unless HEALTHCHECK_DEBUG=1.
#
# These prints go to stdout, and the webapp streams stdout LIVE into a progress
# box the prospect can read over the rep's shoulder while the scan runs. Raw
# domains, page titles and KEEP lines are our plumbing, and they have been on
# that screen since 2026-04-12. Off by default; still one env var away when
# something needs diagnosing.
DEBUG = os.environ.get("HEALTHCHECK_DEBUG") == "1"


def _debug(msg):
    """Print only when HEALTHCHECK_DEBUG=1."""
    if DEBUG:
        print(msg)


def _join_human(items):
    """['A','B','C'] -> 'A, B and C'. For a line a prospect reads."""
    items = [str(i) for i in items if i]
    if not items:
        return ""
    if len(items) == 1:
        return items[0]
    return ", ".join(items[:-1]) + " and " + items[-1]

def is_generic_title(title):
    if not title:
        return True
    cleaned = re.sub(r"[^a-zA-Z\s]", " ", title).lower()
    words = [w for w in cleaned.split() if w]
    if not words:
        return True
    non_generic = [w for w in words if w not in GENERIC_TITLE_WORDS and len(w) >= 3]
    return len(non_generic) == 0


# Atomic word dictionary for splitting concatenated home health domain
# names.
_DOMAIN_WORD_SPLITS = sorted([
    "home", "health", "medicare", "nursing", "skilled", "care", "agency",
    "services", "service", "family", "and", "of", "the", "for", "at",
    "best", "trusted", "premier", "professional", "preferred", "first",
    "always", "right", "personal", "private", "duty",
],
    key=len, reverse=True,
)

_SHORT_PARTICLES = {"at", "of", "my"}
_MIN_STUB_LEN = 3


def humanize_domain(domain):
    """Convert 'bayada-homehealth.com' -> 'Bayada Home Health'. Splits
    camelCase-ish concatenated home health domains using a greedy word
    dictionary, with a minimum-stub guard so short residuals don't slip
    through."""
    if not domain:
        return ""
    domain = re.sub(r"^https?://", "", domain)
    domain = re.sub(r"^www\.", "", domain)
    host = domain.split("/")[0]
    parts = host.split(".")
    sld = parts[-2] if len(parts) >= 2 else parts[0]
    pieces = [p for p in re.split(r"[-_]", sld) if p]
    expanded = []
    for p in pieces:
        remaining = p.lower()
        found_any = True
        segments = []
        while remaining and found_any:
            found_any = False
            for word in _DOMAIN_WORD_SPLITS:
                if not remaining.endswith(word):
                    continue
                if len(remaining) < len(word):
                    continue
                stub_len = len(remaining) - len(word)
                if word in _SHORT_PARTICLES and stub_len > 0 and stub_len < 3:
                    continue
                if stub_len > 0 and stub_len < _MIN_STUB_LEN:
                    continue
                segments.insert(0, word)
                remaining = remaining[: -len(word)]
                found_any = True
                break
        if remaining:
            segments.insert(0, remaining)
        expanded.extend(segments if segments else [p])
    return " ".join(p.capitalize() for p in expanded)


def display_name_from_result(result):
    """Return the humanized domain as the display name for an organic
    result. Page titles are unreliable; the domain is the actual brand."""
    domain = (result.get("domain") or "").strip()
    if domain:
        return humanize_domain(domain)
    return (result.get("title") or "").strip()


def is_real_homehealth_result(result):
    """Decide whether an organic SERP result looks like a real home health
    agency website (vs. Care Compare, lead-gen aggregators, info articles,
    gov sites)."""
    domain = (result.get("domain") or "").lower()
    title = (result.get("title") or "").lower()

    if not domain:
        return False

    for bad in DIRECTORY_DOMAINS:
        if bad == domain or domain.endswith("." + bad):
            return False

    for pat in INFO_TITLE_PATTERNS:
        if re.search(pat, title):
            return False

    return True


# ----------------------------- helpers -----------------------------


def get_google_api_key():
    key = os.environ.get("GOOGLE_API_KEY", "")
    if key:
        return key
    try:
        result = subprocess.run(
            ["powershell", "-Command",
             "[System.Environment]::GetEnvironmentVariable('GOOGLE_API_KEY', 'User')"],
            capture_output=True, text=True, timeout=5
        )
        return result.stdout.strip()
    except Exception:
        return ""


def fuzzy_name_match(a, b):
    if not a or not b:
        return False
    na = re.sub(r"[^a-z0-9 ]", "", a.lower()).strip()
    nb = re.sub(r"[^a-z0-9 ]", "", b.lower()).strip()
    if not na or not nb:
        return False
    if na in nb or nb in na:
        return True
    a_words = [w for w in na.split() if len(w) > 2]
    if a_words and all(w in nb for w in a_words):
        return True
    return False


# --- state-checked geocode: byte-identical in all five booth tools, enforced by
# tradeshow-healthcheck-homecare/scripts/test_geocode_state_guard.py ---
# A LOOKUP THAT CANNOT REFUSE A WRONG-STATE ANSWER IS THE DEFECT, whichever
# service it asks (Welton, 2026-10-13). Google fails less often than Nominatim;
# it does not tell you when it failed. When the request names a state, only an
# answer in that state is used.
_US_STATE_CODES = frozenset(
    "AL AK AZ AR CA CO CT DE FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO "
    "MT NE NV NH NJ NM NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY DC".split())


def _requested_state(address):
    """The two-letter state the request names ('Orange, CT', 'Orange CT 06477',
    '..., CT 06477, USA'), or None when it names none."""
    m = re.search(r"\b([A-Za-z]{2})\b(?:\s+\d{5}(?:-\d{4})?)?(?:\s*,?\s*(?:USA|United States))?\s*$",
                  address or "")
    st = m.group(1).upper() if m else None
    return st if st in _US_STATE_CODES else None


def _result_in_state(result, state):
    return any("administrative_area_level_1" in (c.get("types") or []) and c.get("short_name") == state
               for c in result.get("address_components") or [])


# A TOWN IS NOT ITS COUNTY (Welton, 2026-10-14). A place lookup never returns
# a county-, state- or country-level answer; a street or town answer passes.
# Byte-identical in every Google lookup that carries it; enforced by
# ops/test_town_not_county.py.
_REGION_TYPES = {"administrative_area_level_1", "administrative_area_level_2", "country"}


def _not_a_region(results):
    kept = [r for r in results if not set(r.get("types") or ()) & _REGION_TYPES]
    if results and not kept:
        print("  WARNING: only a county- or state-level geocode came back; refusing it")
    return kept


def geocode(address, api_key):
    want = _requested_state(address)
    url = f"{GEOCODE_API_URL}?{urllib.parse.urlencode({'address': address, 'key': api_key})}"
    try:
        with urllib.request.urlopen(url, timeout=15) as r:
            data = json.loads(r.read().decode("utf-8"))
        results = _not_a_region(data.get("results") or [])
        for res in results:
            if want and not _result_in_state(res, want):
                continue
            loc = res["geometry"]["location"]
            return loc["lat"], loc["lng"]
        if want and results:
            print(f"WARNING: no in-state geocode for {address!r}; refusing out-of-state answers")
    except Exception:
        pass
    return None, None


def places_text_search(query, api_key, lat=None, lng=None, radius=15000, max_results=10):
    headers = {
        "Content-Type": "application/json",
        "X-Goog-Api-Key": api_key,
        "X-Goog-FieldMask": PLACES_FIELD_MASK,
    }
    body = {"textQuery": query, "maxResultCount": max_results}
    if lat is not None and lng is not None:
        body["locationBias"] = {
            "circle": {
                "center": {"latitude": lat, "longitude": lng},
                "radius": radius,
            }
        }
    body_bytes = json.dumps(body).encode("utf-8")
    try:
        req = urllib.request.Request(
            PLACES_API_URL, data=body_bytes, headers=headers, method="POST"
        )
        with urllib.request.urlopen(req, timeout=20) as r:
            return json.loads(r.read().decode("utf-8"))
    except Exception as e:
        return {"error": str(e)}


def parse_places(data):
    out = []
    for p in data.get("places", []):
        out.append({
            "name": p.get("displayName", {}).get("text", ""),
            "address": p.get("formattedAddress", ""),
            "rating": p.get("rating"),
            "review_count": p.get("userRatingCount"),
            "status": p.get("businessStatus", ""),
            "website": p.get("websiteUri", ""),
            "maps_url": p.get("googleMapsUri", ""),
        })
    return out


# ----------------------------- check functions -----------------------------


def check_google_intel(business, city, state, phone="", pin=None):
    """Wrap quick-intel/google_intel.py for target + competitor data."""
    repo_root = SCRIPT_DIR.parents[2]
    intel_script = repo_root / "my-skills" / "quick-intel" / "scripts" / "google_intel.py"
    try:
        result = subprocess.run(
            [
                sys.executable, str(intel_script),
                "--business", business,
                "--city", city,
                "--state", state,
                # The prospect's phone confirms their own listing (Welton 2026-10-29).
                *(["--phone", phone] if phone else []),
                "--town-fallback",
                # The town's place, so Google answers for the town and not for wherever this runs (Welton
                # 2026-10-29); without one the lookup searches with words only and records why.
                *(["--latlng", "%s,%s" % tuple((pin or {}).get("at"))] if (pin or {}).get("pinned") else []),
                "--pin-from", (pin or {}).get("from") or (pin or {}).get("why") or "no place passed to the scan",
                "--vertical", "home health",
            ],
            capture_output=True, text=True, timeout=30
        )
        if result.returncode != 0:
            return {"error": result.stderr.strip() or "google_intel failed"}
        return json.loads(result.stdout)
    except Exception as e:
        return {"error": str(e)}


# ----------------------------- buckets -----------------------------

# A "bucket" is one (label, query, geo-city) triple that gets its own
# SERP fetch. We run "home health" + "home health agency" in every city,
# plus "medicare home health" in the home city only. With 2 cities that's
# 5 buckets; with 3 cities, 7 buckets.

def build_buckets(cities, state):
    """Return list of (label, query, geo_city) tuples."""
    buckets = []
    home_city = cities[0]
    for c in cities:
        buckets.append(
            (f"home health / {c}", f"home health {c} {state}", c)
        )
        buckets.append(
            (f"home health agency / {c}", f"home health agency {c} {state}", c)
        )
    buckets.append(
        (f"medicare home health / {home_city}",
         f"medicare home health {home_city} {state}", home_city)
    )
    return buckets


def build_pack_from_seo(buckets, seo_per_bucket):
    """Derive 3-Pack results from the local_pack data already parsed out
    of each bucket's Google SERP."""
    out = {"buckets": [b[0] for b in buckets], "results": {}}
    for label, _, _ in buckets:
        d = seo_per_bucket.get(label) or {}
        err = d.get("error")
        if err:
            # See .claude/rules/serp-scraping.md: a failed fetch must never
            # render as a negative finding.
            out["results"][label] = {
                "rank": None, "in_3_pack": False, "top_3": [], "error": err,
            }
            continue
        lp = d.get("local_pack") or {}
        out["results"][label] = {
            "rank": lp.get("rank"),
            "in_3_pack": bool(lp.get("in_3_pack")),
            "top_3": lp.get("top_3") or [],
            "maybe_rank": lp.get("maybe_rank"),
            "no_id": lp.get("no_id"),
            # Carried so the renderers can tell a CONFIRMED absence of a map
            # pack from one nobody could confirm. Without it the two collapse
            # and print the same sentence.
            "confirmed_empty": bool(lp.get("confirmed_empty")),
            "pack_note": lp.get("pack_note"),
        }
    for key, row in out["results"].items():
        door = (seo_per_bucket.get(key) or {}).get("door")
        if door is None or door.get("error") == measured.NO_DOOR:
            row["door"] = {"error": measured.NO_DOOR}
        elif door.get("error"):
            row["door"] = {"rank": None, "in_3_pack": False, "top_3": [], "error": door["error"]}
        else:
            lp = door.get("local_pack") or {}
            row["door"] = {"rank": lp.get("rank"), "in_3_pack": bool(lp.get("in_3_pack")),
                           "top_3": lp.get("top_3") or [], "maybe_rank": lp.get("maybe_rank"),
                           "no_id": lp.get("no_id"), "confirmed_empty": bool(lp.get("confirmed_empty")),
                           "pack_note": lp.get("pack_note")}
    return out


def ddg_html_search(query):
    """DuckDuckGo HTML search; returns list of {title, url}."""
    url = "https://html.duckduckgo.com/html/?" + urllib.parse.urlencode({"q": query})
    try:
        r = requests.get(url, headers={"User-Agent": USER_AGENT}, timeout=15)
        html = r.text
    except Exception:
        return None      # couldn't check: never an empty answer
    if r.status_code != 200 or ('result__a' not in html and 'No results' not in html):
        return None      # not a results page (a block or a challenge page): couldn't check
    results = []
    pattern = re.compile(
        r'<a[^>]+class="result__a"[^>]+href="([^"]+)"[^>]*>(.*?)</a>',
        re.IGNORECASE | re.DOTALL,
    )
    for m in pattern.finditer(html):
        href = m.group(1)
        title = re.sub(r"<[^>]+>", "", m.group(2)).strip()
        if "uddg=" in href:
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(href).query)
            href = qs.get("uddg", [href])[0]
        results.append({"title": title, "url": href})
        if len(results) >= 15:
            break
    return results


def check_seo_per_bucket(business, website, buckets, own_cids=(), state="", listings=(), door=None, phones=(), street=""):
    """For each bucket, run the SERP rank script with that bucket's query."""
    biz_domain = ""
    if website:
        try:
            biz_domain = urllib.parse.urlparse(
                website if website.startswith("http") else "https://" + website
            ).netloc.lower().replace("www.", "")
        except Exception:
            biz_domain = ""

    serp_script = SCRIPT_DIR / "google_serp_rank.py"
    # Where their listing's website leads, opened once a scan and only when a miss would print (measured.follow_miss).
    leads = functools.lru_cache(maxsize=None)(lambda: measured.leads_to(website))

    def run_one(bucket, latlng=None):
        label, query, geo_city = bucket
        try:
            result = subprocess.run(
                [
                    sys.executable, str(serp_script),
                    "--business", business,
                    "--domain", website or "",      # the whole listing website: a page on a company-wide site (W8)
                    # Town AND state, like home care and franchise (Welton 2026-10-21): a bare
                    # town skips the out-of-state guard in geocode_city_osm.
                    "--city", f"{geo_city} {state}".strip(),
                    "--queries", query,
                    "--cids", ",".join(own_cids),
                    # The phone and street on their own listing: whose page ranks on a shared franchise website
                    # (measured.franchise_rank, Welton 2026-11-04).
                    "--phones", ",".join(p for p in phones if p),
                    "--street", street or "",
                    *(["--latlng", "%s,%s" % tuple(latlng)] if latlng else []),
                ],
                capture_output=True, text=True, timeout=120,
            )
            if result.returncode != 0:
                return label, {
                    "query": query, "rank": None, "top_3": [], "ads": [],
                    "error": result.stderr.strip()[:200] or "serp script failed",
                }
            data = json.loads(result.stdout)
        except subprocess.TimeoutExpired:
            return label, {
                "query": query, "rank": None, "top_3": [], "ads": [],
                "error": "timeout",
            }
        except Exception as e:
            return label, {
                "query": query, "rank": None, "top_3": [], "ads": [],
                "error": str(e),
            }

        match = next(
            (x for x in data.get("queries", []) if x.get("query") == query), None
        )
        if not match:
            return label, {
                "query": query, "rank": None, "top_3": [], "ads": [],
                "error": "no result",
            }
        if match.get("error"):
            return label, {
                "query": query, "rank": None, "top_3": [],
                "ads": match.get("ads") or [],
                "error": match["error"],
            }
        raw_results = match.get("results") or []
        _debug(f"[DEBUG SEO {label}] raw results count: {len(raw_results)}")
        for i, r in enumerate(raw_results[:6]):
            _debug(
                f"[DEBUG SEO {label}] #{i+1}: "
                f"domain={r.get('domain')!r} "
                f"title={(r.get('title') or '')[:80]!r}"
            )
        sys.stdout.flush()

        # Real business names only, on their own sites; the prospect's own result
        # prints their name written properly (scripts/organic_names.py, Welton
        # 2026-10-20: "Mapquest", "Clarkcountynv" and "Lapaloma" on the La Paloma
        # sheet). The old directory filter stays as an extra skip only.
        measured.follow_miss(match, raw_results, website, leads)
        top_3 = organic_names.top_names(
            raw_results, website, business,
            skip=lambda r: not is_real_homehealth_result(r), town=geo_city, listings=listings)
        above = organic_names.above_names(raw_results, website, business, rank=match.get("rank"), listings=listings)
        sys.stdout.flush()

        raw_ads = match.get("ads") or []
        _debug(f"[DEBUG ADS {label}] raw ads count: {len(raw_ads)}")
        for i, a in enumerate(raw_ads[:8]):
            _debug(
                f"[DEBUG ADS {label}] #{i+1}: "
                f"name={a.get('name')!r} domain={a.get('domain')!r}"
            )
        sys.stdout.flush()

        return label, {
            "query": query,
            "rank": match.get("rank"),
            # No website to compare: no result can be called theirs (scripts/measured.py).
            "organic_error": match.get("organic_error"),
            "organic_maybe": match.get("organic_maybe"),
            "list_confirmed": bool(match.get("list_confirmed")),
            "top_3": top_3,
            # Nobody is named above them off a list that is not proven to be Google's real one (measured, SWAPPED RESULTS).
            "above": above if match.get("list_confirmed") and not (match.get("organic_error") or match.get("organic_maybe")) else [],
            "ads": raw_ads,
            "local_pack": match.get("local_pack") or {
                "rank": None, "in_3_pack": False, "top_3": []
            },
        }

    # The same searches from the prospect's own address, alongside (Welton 2026-10-22). Each row keeps its
    # town-centre answer where every reader looks, and the office answer beside it as "door".
    door_pool = ThreadPoolExecutor(max_workers=max(1, len(buckets))) if door else None
    door_futs = [door_pool.submit(measured.double_read, run_one, k, door, split=measured.SPLIT_READS_OFFICE) for k in buckets] if door else []
    out = {}
    with ThreadPoolExecutor(max_workers=max(1, len(buckets))) as ex:
        futures = [ex.submit(measured.double_read, run_one, b) for b in buckets]
        # One line per CITY, not per bucket. A bucket label carries our
        # query structure ("cremation / Chattanooga"); the rep's screen
        # should show the town, not the plumbing. A city is announced
        # once its last bucket lands, so the order still reflects real
        # progress and cities still finish out of order.
        city_of = {b[0]: b[2] for b in buckets}
        remaining = {}
        for _c in city_of.values():
            remaining[_c] = remaining.get(_c, 0) + 1
        for f in as_completed(futures):
            label, data = f.result()
            out[label] = data
            _city = city_of.get(label)
            if _city:
                remaining[_city] -= 1
                if remaining[_city] == 0:
                    print(f"  {_city} ... done")
                    sys.stdout.flush()
    for f in door_futs:
        key, data = f.result()
        if key in out:
            out[key]["door"] = data
    if door_pool:
        door_pool.shutdown()
    for key in out:
        out[key].setdefault("door", {"error": measured.NO_DOOR})
    return out


def check_website(website):
    if not website:
        return {
            "error": "no website on Google listing",
            "checks": {},
            "grade": None,
            "unverified": True,
            "unverified_reason": "No website listed on Google profile",
        }
    result = website_audit.audit(website)
    err = (result.get("error") or "").lower()
    is_blocked = (
        "403" in err
        or "timeout" in err
        or "fetch failed" in err
        or "ssl" in err
        or err.startswith("http 4")
        or err.startswith("http 5")
    )
    if is_blocked or (result.get("error") and not result.get("checks")):
        result["grade"] = None
        result["unverified"] = True
        refused = "403" in err or "429" in err or "blocked" in err or "captcha" in err
        result["unverified_reason"] = result.get("unverified_reason") or (
            "Website blocked our scan" if refused else "Couldn't check (the site did not load for us)")
    return result


def _snapshot_line(site, found, not_found):
    """Facebook / Yelp in the live log: found, not found, or couldn't check when the search failed."""
    site = site or {}
    if site.get("url"):
        return found
    return not_found if site.get("checked", True) else "Couldn't check"


def check_reviews_snapshot(business, city, state, google_data):
    """Pull review counts from Google + try FB and Yelp via search."""
    snapshot = {
        "google": {
            "count": (google_data.get("target") or {}).get("review_count"),
            "rating": (google_data.get("target") or {}).get("rating"),
        },
        "facebook": {"count": None, "rating": None, "url": ""},
        "yelp": {"count": None, "rating": None, "url": ""},
    }

    fb_results = ddg_html_search(f'"{business}" {city} {state} site:facebook.com')
    snapshot["facebook"]["checked"] = fb_results is not None and not (
        not snapshot["facebook"]["url"] and any("facebook.com" in r["url"] for r in (fb_results or [])))
    for r in (fb_results or [])[:5]:
        # Theirs only when the page's title carries their name; a page that does not is not "found", and
        # pages that came back unnamed make it couldn't check (Welton 2026-10-21).
        if "facebook.com" in r["url"] and "/pages" not in r["url"] and name_matcher.name_matches(r.get("title") or "", business):
            snapshot["facebook"]["url"] = r["url"]
            break

    yelp_results = ddg_html_search(f'"{business}" {city} {state} site:yelp.com')
    snapshot["yelp"]["checked"] = yelp_results is not None and not (
        not snapshot["yelp"]["url"] and any("yelp.com/biz" in r["url"] for r in (yelp_results or [])))
    for r in (yelp_results or [])[:5]:
        if "yelp.com/biz" in r["url"] and name_matcher.name_matches(r.get("title") or "", business):
            snapshot["yelp"]["url"] = r["url"]
            m = re.search(r"(\d+)\s+reviews?", r["title"], re.IGNORECASE)
            if m:
                snapshot["yelp"]["count"] = int(m.group(1))
            break

    return snapshot


def _strict_name_match(target, candidate):
    """Strict business-name comparison for ad-vs-competitor matching."""
    def norm(s):
        s = re.sub(r"[^a-z0-9 ]", " ", (s or "").lower())
        s = re.sub(r"\s+", " ", s).strip()
        for suf in (" llc", " inc", " corp", " co", " ltd"):
            if s.endswith(suf):
                s = s[: -len(suf)]
        return s

    a = norm(target)
    b = norm(candidate)
    if not a or not b:
        return False
    if len(a) < 5 or len(b) < 5:
        return False
    return a in b or b in a


# Words that don't distinguish a local home health agency from a national
# operator brand or generic vertical vocabulary. National HH consolidators
# (Amedisys, LHC, Encompass, BAYADA corporate, Interim) use corporate
# brand names that may collide with locally-owned agencies.
FRANCHISE_STOPWORDS = {
    # Generic HH / vertical vocabulary
    "home", "health", "homehealth", "medicare", "skilled", "nursing",
    "care", "agency", "agencies", "services", "service", "family",
    "patient", "patients", "professional", "trusted", "premier", "preferred",
    "personal", "private", "first", "always", "right",
    # National HH operators (parent brand portion only)
    "amedisys", "lhc", "lhcgroup", "encompass", "bayada", "interim",
    "addus", "almost", "kindred", "heartland", "compassus",
    # Connectives / corporate suffixes
    "in", "of", "the", "and", "for", "to", "with", "at", "by", "on",
    "co", "inc", "llc", "corp", "ltd", "company", "limited", "group",
    # Direction qualifiers too common to be distinctive alone
    "north", "south", "east", "west", "central", "greater", "metro",
    "area", "region", "regional", "county",
}


def distinctive_tokens(name):
    """Return tokens that distinguish a local agency from generic
    vocabulary or parent-operator brands."""
    if not name:
        return set()
    tokens = re.findall(r"[a-z0-9]+", name.lower())
    distinctive = [t for t in tokens if t not in FRANCHISE_STOPWORDS and len(t) >= 3]
    if distinctive:
        return set(distinctive)
    return set(t for t in tokens if len(t) >= 4)


CONNECTOR_TOKENS = {
    "of", "the", "and", "for", "in", "to", "at", "by", "on",
    "a", "an", "with", "from", "or",
    "co", "inc", "llc", "corp", "ltd", "company", "limited", "group",
    "md", "wa", "ca", "az", "fl", "tx", "ny", "co", "nv", "wi", "va",
    "or", "il", "ga", "nc", "sc", "tn", "ky", "oh", "pa", "nj", "ma",
    "mn", "mi", "mo", "ks", "ne", "ia", "in", "ar", "la", "ms", "al",
}


def normalize_domain(d):
    """Strip protocol, www, and path; return lowercase host or empty."""
    if not d:
        return ""
    d = d.strip().lower()
    d = re.sub(r"^https?://", "", d)
    if d.startswith("www."):
        d = d[4:]
    d = d.split("/")[0].split("?")[0]
    return d


def build_ads_per_bucket(business, competitors, seo_per_bucket, prospect_website=""):
    """For each bucket, derive ads info from that bucket's SERP ad block.

    Prospect-as-running detection: domain-only match first (highest
    precision), then name-based fallback via the shared name_matcher
    when the SERP scraper returns no display domain.

    National operator ads (Amedisys, LHC, Encompass corporate, BAYADA
    corporate, Interim) running on parent domains do NOT match a local
    agency's domain. The name-fallback is symmetric/normalized so common
    suffix variants like "Bayada Home Health" vs "Bayada Home Health
    Care" still match.
    """
    prospect_domain = normalize_domain(prospect_website)

    out = {}
    for label, data in seo_per_bucket.items():
        ads_list = data.get("ads") or []

        # An ad's headline is its copy, not its maker: an ad is named only by its link, and every
        # other ad is counted and named by nobody (scripts/ads_words.py, Welton 2026-10-21).
        names, unnamed, comp_names = ads_words.advertisers(ads_list, competitors, business, prospect_website)

        prospect_match = None
        prospect_site_maybe = None
        # 1) Domain-only match
        # Theirs by its address (scripts/measured.py page_verdict, W8): their whole domain, or
        # their own page on a company-wide site. Elsewhere on that site: could not confirm.
        if prospect_domain:
            for adv in ads_list:
                v = measured.page_verdict((adv or {}).get("url") or (adv or {}).get("domain", ""),
                                          prospect_website)
                if v == measured.THEM:
                    prospect_match = (adv or {}).get("name") or (adv or {}).get("domain", "")
                    break
                if v == measured.CANT_TELL and prospect_site_maybe is None:
                    prospect_site_maybe = (adv or {}).get("domain", "")
        # 2) Name-based fallback when domain field is empty
        # 2) A name alone is not proof (Welton 2026-10-20; prospect_identity's rule). An ad under their
        # name with no readable link, or when their own site is unknown, MAY be theirs: never "seen",
        # never "not seen" (scripts/ads_words.py). An ad whose link is known and is not theirs is not.
        prospect_maybe = None
        if not prospect_match and business:
            for adv in ads_list:
                adv_name = (adv or {}).get("name", "")
                if not adv_name:
                    continue
                if prospect_domain and normalize_domain((adv or {}).get("domain", "")):
                    continue
                if name_matcher.name_matches(business, adv_name):
                    prospect_maybe = adv_name
                    break

        comp_hits = [{"name": n} for n in comp_names]
        prospect_maybe_site = bool(not prospect_match and not prospect_maybe and prospect_site_maybe)
        if prospect_maybe_site:
            prospect_maybe = prospect_site_maybe

        out[label] = {
            "prospect_running_ads": bool(prospect_match),
            "prospect_match": prospect_match,
            "prospect_maybe_ad": prospect_maybe,
            "all_advertisers": names,
            "ads_unnamed": unnamed,
            "competitors_running_ads": comp_hits,
            # No website: their ad cannot be recognized by its link (scripts/measured.py).
            "theirs_unknown": not prospect_domain,
            "prospect_maybe_site": prospect_maybe_site,
            # Derived from the SAME per-city SERP record, so it inherits that
            # record's failure. Without this the ads row reads a failed fetch
            # as an empty ad block and prints "No ads detected" -- a finding
            # nobody measured.
            "error": data.get("error"),
        }
    return out


# ----------------------------- grading -----------------------------


def grade_reviews(target_count, comp_count=0):
    """Same relative scale as homecare:
        A = more reviews than top competitor, OR 100+ total
        B = 50-99
        C = 20-49
        D = 5-19
        F = 0-4
    """
    if target_count is None:
        return "F"
    if (comp_count and target_count > comp_count) or target_count >= 100:
        return "A"
    if target_count >= 50:
        return "B"
    if target_count >= 20:
        return "C"
    if target_count >= 5:
        return "D"
    return "F"


def grade_count_based(found, total):
    """A=found in all, B=found in most (>1 but not all), C=found in 1, F=none."""
    if total == 0:
        # NOTHING WAS MEASURED. Returning "F" here silently undoes the two
        # graders below, which go out of their way to drop unscanned cities
        # so that "we could not check 2 of 3" never renders as "you are
        # missing from 2 of 3" -- and then hand this function total=0 on a
        # total outage, the very case they exist for. overall_grade already
        # skips None as an unverified check; this is that value.
        return None
    if found == 0:
        return "F"
    if found == total:
        return "A"
    if found == 1:
        return "C"
    return "B"


def grade_3pack_multi(pack):
    results = pack.get("results") or {}
    buckets = pack.get("buckets") or list(results.keys())
    # A bucket we could not scan is not one they are absent from.
    # A row with no map pack leaves the denominator whether or not the
    # absence was confirmed. You cannot grade a business on a channel
    # Google does not serve for that search, and an unconfirmed empty
    # is not a measurement at all. A zero denominator already returns
    # None rather than F.
    buckets = [b for b in buckets
               if not (results.get(b) or {}).get("error")
               and (results.get(b) or {}).get("top_3")
               and not (results.get(b) or {}).get("maybe_rank")
               and not (results.get(b) or {}).get("no_id")]
    # Both points count (Welton 2026-10-22): found from their office and missing from the town's center is one
    # hit and one miss. The office rows pass the same test as the town rows.
    rows = [results.get(k) or {} for k in buckets]
    rows += [r for r in ((v or {}).get("door") for v in results.values())
             if r and not r.get("error") and r.get("top_3") and not r.get("maybe_rank") and not r.get("no_id")]
    return grade_count_based(sum(1 for r in rows if r.get("in_3_pack")), len(rows))



def grade_ads_multi(ads_per_bucket):
    """Not graded (Welton 2026-10-21): one look per search shows what was seen, not whether they advertise.
    An F from one look was a claim nothing measured, and an A from one look is no stronger; the row reports
    what was seen (scripts/ads_words.py) and the overall grade is over the graded rows."""
    return None
    # Same reasoning as grade_3pack_multi: one we
    # could not scan is not one they are absent from, so it leaves the
    # denominator entirely. This grader never had that filter.
    buckets = [k for k in ads_per_bucket
               if not (ads_per_bucket.get(k) or {}).get("error")
               and not (ads_per_bucket.get(k) or {}).get("theirs_unknown")
               and not ((ads_per_bucket.get(k) or {}).get("prospect_maybe_ad")
                        and not (ads_per_bucket.get(k) or {}).get("prospect_running_ads"))]
    total = len(buckets)
    found = sum(
        1 for b in buckets if (ads_per_bucket.get(b) or {}).get("prospect_running_ads")
    )
    return grade_count_based(found, total)


def overall_grade(grades):
    """Average of the measured grades; None when nothing was measured, never an F (scripts/measured.py)."""
    return measured.overall_grade(grades)


# ----------------------------- printing -----------------------------


def print_header(business, city, state):
    title = f"ONLINE HEALTH CHECK | {business} {city}, {state}"
    bar = "=" * max(60, len(title) + 4)
    print()
    print(bar)
    print(title)
    print(bar)
    print()
    sys.stdout.flush()


def print_section(label, body):
    print(f"{label}")
    for line in body:
        print(f"  {line}")
    print()
    sys.stdout.flush()


# ----------------------------- main -----------------------------


def run_health_check(business, cities, state, listing=None, phone="", pin=None):
    """cities: list of city names (1-3). First entry is the home city."""
    api_key = get_google_api_key()
    if not api_key:
        print("ERROR: GOOGLE_API_KEY not set in environment.")
        sys.exit(1)

    home_city = cities[0]
    print_header(business, home_city, state)
    started = time.time()

    buckets = build_buckets(cities, state)
    bucket_labels = [b[0] for b in buckets]

    results = {
        "business": business,
        "city": home_city,
        "cities": list(cities),
        "buckets": bucket_labels,
        "state": state,
        "vertical": "home health",
        "scanned_at": datetime.datetime.now().isoformat(),
    }

    print(f"Pulling Google data for {home_city}, {state}...")
    sys.stdout.flush()
    # The phone the rep typed, else the phone on the listing the owner confirmed as theirs: either one
    # confirms their listing, and "nearby" is then measured from it (Welton 2026-10-29). Without one,
    # nearby is measured from the town and the review gap cannot be given.
    if not phone and listing_confirm.known(listing):
        phone = listing.get("phone") or ""
    # pin: the "Is this your address?" lookup's pin record (state_check.town_pin), reused so the scan's Places
    # searches are pinned to the same place; None means the caller looked no town up (Welton 2026-10-29).
    intel = check_google_intel(business, home_city, state, phone=phone, pin=pin)
    if listing is not None:
        # The booth app asked the rep "Is this your address?" (scripts/listing_confirm.py).
        # Not confirmed: nothing is taken from Google's first answer for the name.
        intel = listing_confirm.apply(intel, listing)
    results["google_intel"] = intel
    # Where the Places searches were pinned, or why not: the town's place the scan was given (in the app, the
    # one the "Is this your address?" lookup was pinned to), and what the scan's own lookup recorded.
    results["places_pin"] = {"town": pin or {"pinned": False, "why": "no place passed to the scan"},
                             "scan": intel.get("places_pin")}
    target = intel.get("target") or {}
    # A listing we can stand behind; otherwise every number from it reads "Couldn't check"
    # (also when the lookup itself failed, which used to print "NOT FOUND" and a full gap).
    known = listing_confirm.known(target)
    # Google marks their listing closed: said in Google's words, its reviews and map position not graded, and a
    # rival Google marks closed is never named (scripts/measured.py, Welton 2026-10-28).
    closed = measured.closed_word(target) if known else None
    competitors = measured.open_rivals(intel.get("competitors") or [])
    # The prospect's own listing's place id: how map cards are matched to
    # them (scripts/map_identity.py, Welton 2026-10-20).
    own_cids = map_identity.own_cids(target, business)
    website = target.get("website", "")

    target_count = (target.get("review_count") or 0) if known else None
    target_rating = target.get("rating")
    print_section(
        "GOOGLE REVIEWS:",
        [
            (f"{target_count} {measured.reviews_word(target_count)}, {target_rating if target_rating is not None else '-'} stars"
             if known and not closed else measured.closed_log_reviews(target, closed) if closed
             else listing_confirm.reason(target))
        ],
    )

    if competitors:
        # Filter the prospect itself out of the competitor list before
        # picking the top.
        def _is_self(name):
            if not name or not business:
                return False
            return name_matcher.name_matches(business, name)
        real_comps = [c for c in competitors if not measured.same_listing(c, target, business)]
        if real_comps:
            top_comp = max(
                real_comps,
                key=lambda c: (c.get("review_count") or 0),
            )
            print_section(
                "MOST-REVIEWED NEARBY LISTING:",
                [
                    f"{top_comp.get('name', '?')}: "
                    f"{top_comp.get('review_count') or 0} {measured.reviews_word(top_comp.get('review_count') or 0)}, "
                    f"{top_comp.get('rating') or '-'} stars"
                ],
            )
            results["top_competitor"] = top_comp
            gap = ((top_comp.get("review_count") or 0) - target_count) if known and not closed else 0
            if gap > 0:
                print_section(
                    "REVIEW GAP:",
                    [f"{gap} {measured.reviews_word(gap)} behind"],
                )
                results["review_gap"] = gap

    if not results.get("top_competitor"):
        # Nothing named: said plainly, never left blank or guessed (measured.no_rival_line, Welton 2026-10-30).
        print_section("MOST-REVIEWED NEARBY LISTING:", [measured.no_rival_line(intel)])

    # Plain language on purpose: a prospect reads this over the rep's
    # shoulder, and "SEO+3-Pack" means nothing to them.
    # When the searches ran, for "All searches run at ..." (scripts/measured.py, Welton 2026-10-22).
    results["searched_at"] = datetime.datetime.now(datetime.timezone.utc).isoformat()
    print(
        f"Checking {_join_human(cities)}. Map results, search results, website and reviews.\n"
    )
    sys.stdout.flush()

    with ThreadPoolExecutor(max_workers=4) as ex:
        futures = {
            ex.submit(ads_records.check, website): "ads_records",
            ex.submit(check_seo_per_bucket, business, website, buckets, own_cids, state, intel.get("nearby_listings") or [], measured.door_point(target) if known else None, phones=[target.get("phone")] if known else (), street=target.get("address") if known else ""): "seo",
            ex.submit(check_website, website): "website",
            ex.submit(check_reviews_snapshot, business, home_city, state, intel): "reviews",
        }
        for fut in as_completed(futures):
            name = futures[fut]
            try:
                results[name] = fut.result()
            except Exception as e:
                results[name] = {"error": str(e)}

    if not known and isinstance(results.get("website"), dict) and results["website"].get("unverified"):
        # The website comes from the listing; with none confirmed there is none to read.
        results["website"]["unverified_reason"] = listing_confirm.reason(target)

    results["3pack"] = build_pack_from_seo(buckets, results.get("seo", {}))

    # Print 3-Pack
    pack = results.get("3pack", {})
    pack_results = pack.get("results", {})
    label_width = max(len(b) for b in bucket_labels) + 4

    def fmt_pack_line(label):
        d = pack_results.get(label) or {}
        lab = f"{label}:"
        if not d or "error" in d:
            return f"{lab:<{label_width}} Couldn't check this search"
        top_3_list = d.get("top_3", []) or []
        if not top_3_list:
            if d.get("confirmed_empty"):
                return (f"{lab:<{label_width}} Google shows no map "
                        f"pack for this search")
            # Not confirmed. Deliberately says nothing about the prospect: an
            # empty pack from one backend is usually a measurement problem,
            # and a rep reads this row out loud.
            return (f"{lab:<{label_width}} Map results "
                    f"unconfirmed for this search")
        top_3_str = ", ".join(top_3_list[:3])
        if d.get("in_3_pack"):
            return f"{lab:<{label_width}} FOUND rank {d['rank']} (Top 3: {top_3_str})"
        if d.get("maybe_rank"):
            return (f"{lab:<{label_width}} Couldn't confirm: #{d['maybe_rank']} may be you "
                    f"(Top 3: {top_3_str})")
        if d.get("no_id"):
            return f"{lab:<{label_width}} Couldn't confirm which card is theirs (Top 3: {top_3_str})"
        return f"{lab:<{label_width}} NOT FOUND (Top 3: {top_3_str})"

    pack_grade = None if closed else grade_3pack_multi(pack)
    pack_lines = [f"{b}: " + (measured.closed_map_line(pack_results.get(b), (pack_results.get(b) or {}).get("door"), measured.town_of(b), closed) if closed else measured.map_line(pack_results.get(b), (pack_results.get(b) or {}).get("door"), measured.town_of(b))) for b in bucket_labels]
    pack_lines += [n for n in [measured.office_note([(pack_results.get(k) or {}).get("door") for k in bucket_labels])] if n]
    pack_lines.append(measured.closed_log_map_grade(closed) if closed
                      else f"Grade: {measured.grade_text(pack_grade)}")
    print_section("GOOGLE LOCAL MAP RANKINGS:", pack_lines)
    results["pack_grade"] = pack_grade

    # Print SEO
    seo = results.get("seo", {})
    # Not graded (Welton 2026-10-22): organic rank moved five places in forty minutes on our own re-run, so a
    # letter built on one look is not a grade. The map pack and reviews held still; the overall grade rests on
    # those (and the website), never on organic rank.
    seo_grade = None

    def trim_title(t):
        t = (t or "").replace("&amp;", "&").replace("&#39;", "'") \
                     .replace("&quot;", '"').replace("&#x27;", "'")
        short = re.split(r"\s+[\|•:]\s+|\s+-\s+|\s+–\s+", t, maxsplit=1)[0].strip()
        return (short or t)[:60]

    seo_lines = []
    for b in bucket_labels:
        d = seo.get(b) or {}
        rank = d.get("rank")
        top_3 = d.get("top_3") or []
        cleaned = [trim_title(t) for t in top_3[:3] if t]
        if measured.organic_failed(d):
            # A failed fetch is not an absence. Printing "no organic results"
            # here tells a prospect they rank nowhere when nothing was measured,
            # the fabricated finding the 3-Pack row above already refuses.
            seo_lines.append(
                f"{b}: " + measured.organic_line(d, d.get("door"), measured.town_of(b)))
            # The row is decided. Without this the loop falls through and
            # appends a second, contradictory line for the same city.
            continue
        top_3_str = ", ".join(cleaned)
        # No names to list is not "no organic results" (Welton 2026-10-20): the page was read and the
        # rank stands; scripts/organic_names.py only names real businesses, so the list can be empty.
        top_3_part = f" (Top 3: {top_3_str})" if cleaned else ""
        seo_lines.append(f"{b}: " + measured.organic_line(d, d.get("door"), measured.town_of(b)))
    seo_lines += [n for n in [measured.office_note([(seo.get(k) or {}).get("door") for k in bucket_labels])] if n]
    seo_lines.append(measured.searched_line(results))
    seo_lines.append(measured.SEO_NOT_GRADED if measured.seo_not_graded(results, seo_grade)
                     else f"Grade: {measured.grade_text(seo_grade)}")
    print_section("GOOGLE ORGANIC RANKINGS (SEO):", seo_lines)
    results["seo_grade"] = seo_grade

    # Ads are off the booth sheet (Welton 2026-10-22): 50 of 53 recorded answers from our search source carried no
    # ads while Chrome showed them, so "No ads seen" meant we were blind, not that the market was empty. No row, no
    # summary, no live-log section, no "open lane", and no "couldn't check" in their place, until a source sees ads.
    ads_grade = None
    results["ads_grade"] = None
    # What Google's ad records show for their website, not graded (scripts/ads_records.py, Welton 2026-10-22).
    print_section("GOOGLE ADS:", [ads_records.line(results.get("ads_records"))])

    # Print Website
    web = results.get("website", {})
    if web.get("unverified"):
        reason = web.get("unverified_reason") or web.get("error") or "blocked"
        print_section("WEBSITE:", [
            ">>> %s %s" % (site_reader.moved_note(web), site_reader.MOVED_ASK) if site_reader.moved_note(web) else
            reason if reason.startswith("Couldn't check") else f"Couldn't check: {reason}",
            "Grade: not counted in overall",
        ])
        web_grade = None
    else:
        c = web.get("checks", {})

        def yn(v, true_label="Yes", false_label="No"):
            if v is True:
                return true_label
            if v is False:
                return false_label
            return "Couldn't check"

        psi_score = web.get("pagespeed_score")
        if psi_score is None:
            psi_display = "Unable to test"
        else:
            psi_display = f"{measured.speed_text(web)}/100 " + ("(PASS)" if psi_score >= 50 else "(FAIL)")

        platform = web.get("platform") or "Unknown"
        services_offered = web.get("services_offered") or []
        services_display = (
            f"Yes ({', '.join(services_offered[:5])})"
            if c.get("services_list") and services_offered
            else ("Yes" if c.get("services_list") else ("Couldn't check" if c.get("services_list") is None else "No"))
        )
        star_rating = web.get("cms_star_rating")
        star_display = (
            f"Yes ({star_rating})" if c.get("cms_star_rating") and star_rating
            else ("Yes" if c.get("cms_star_rating") else ("Couldn't check" if c.get("cms_star_rating") is None else "No"))
        )

        web_lines = [
            f"Real photos:               {yn(c.get('real_photos'), 'Yes', 'No (stock detected)')}",
            f"PageSpeed mobile:          {psi_display}",
            f"About/Team page:           {yn(c.get('about_team_page'), 'Yes', 'No (generic or missing)')}",
            f"Intake form:               {yn(c.get('intake_form'), 'Yes', 'Not on the homepage')}",
            f"LocalBusiness schema:      {yn(c.get('localbusiness_schema'), 'Yes', 'No')}",
            f"Google reviews widget:     {yn(c.get('google_reviews_widget'), 'Yes', 'No')}",
            f"Medicare-certified:        {yn(c.get('medicare_certified'), 'Yes', 'No (not stated)')}",
            f"Services list:             {services_display}",
            f"Referral source page:      {yn(c.get('referral_page'), 'Yes', 'No')}",
            f"Star rating on homepage:   {star_display}",
            f"Platform:                  {platform}",
            f"Grade: {web.get('grade') or 'none (too little could be read)'}",
        ]
        print_section("WEBSITE:", web_lines)
        web_grade = web.get("grade")
    results["website_grade"] = web_grade

    # Print Reviews snapshot
    rev = results.get("reviews", {})
    rev_lines = [
        (f"Google:   {rev.get('google', {}).get('count', '-')} {measured.reviews_word(rev.get('google', {}).get('count', '-'))}, "
         f"{rev.get('google', {}).get('rating', '-')} stars")
         if known and not closed else "Google:   " + (measured.closed_log_reviews(target, closed) if closed
                                                     else listing_confirm.reason(target)),
        "Facebook: " + _snapshot_line(rev.get("facebook"), "Page found", "No page turned up in our search"),
        "Yelp:     " + _snapshot_line(
            rev.get("yelp"), ("%s %s (page found)" % (rev["yelp"]["count"], measured.reviews_word(rev["yelp"]["count"]))) if (rev.get("yelp") or {}).get("count")
            else "Page found (review count not read)", "No page turned up in our search"),
    ]
    print_section("REVIEWS SNAPSHOT:", rev_lines)

    top_comp_reviews = (results.get("top_competitor") or {}).get("review_count") or 0
    reviews_grade = grade_reviews(target_count, top_comp_reviews) if known and not closed else None

    grades = [
        reviews_grade,
        pack_grade,
        seo_grade,
        web_grade,
        ads_grade,
    ]
    # Reviews and map are out for a closed listing, so no letter rests on what is left (standing ruling 18).
    overall = None if closed else overall_grade(grades)
    results["overall_grade"] = overall
    results["all_grades"] = {
        "reviews": reviews_grade,
        "3pack": pack_grade,
        "seo": seo_grade,
        "website": web_grade,
        "ads": ads_grade,
    }

    elapsed = round(time.time() - started, 1)
    bar = "=" * 60
    print(bar)
    print(f"OVERALL GRADE: {measured.closed_overall(closed) if closed else measured.grade_text(overall)}    (scan time: {elapsed}s)")
    print(bar)
    print()
    sys.stdout.flush()

    return results


def main():
    parser = argparse.ArgumentParser(description="Trade show health check - home health")
    parser.add_argument("business", nargs="?")
    parser.add_argument("city1", nargs="?", help="Home city")
    parser.add_argument("state", nargs="?")
    parser.add_argument("city2", nargs="?", help="Second city to scan from (optional)")
    parser.add_argument("city3", nargs="?", help="Third city to scan from (optional)")
    parser.add_argument("--phone", default="", help="The business's phone, to confirm their Google listing")
    parser.add_argument("--no-pdf", action="store_true", help="Skip PDF generation")
    args = parser.parse_args()

    business = args.business
    city1 = args.city1
    state = args.state
    city2 = args.city2
    city3 = args.city3

    if not (business and city1 and state):
        print(
            "Usage: python health_check.py "
            "'Home Health Agency Name' 'HomeCity' 'STATE' ['SecondCity'] ['ThirdCity']"
        )
        sys.exit(1)

    cities = [city1]
    if city2 and city2.lower() not in {"skip", "none", "n/a", ""}:
        cities.append(city2)
    if city3 and city3.lower() not in {"skip", "none", "n/a", ""}:
        cities.append(city3)

    import state_check
    # The command line has no "Is this your address?" step, so it looks the town up itself for the pin.
    pin = state_check.town_pin(city1, state, state_check.town_lookup)
    results = run_health_check(business, cities, state, phone=args.phone, pin=pin)

    out_json = SCRIPT_DIR / "temp_health_check.json"
    out_json.write_text(json.dumps(results, indent=2), encoding="utf-8")
    print(f"Raw data saved: {out_json}")

    if not args.no_pdf:
        try:
            import pdf_generator
            pdf_path = pdf_generator.build_pdf(results)
            print(f"PDF generated: {pdf_path}")
        except Exception as e:
            print(f"PDF generation failed: {e}")


if __name__ == "__main__":
    main()
