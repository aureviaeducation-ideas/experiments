import json
import os
import re
import urllib.request
from urllib.parse import urlparse
from datetime import datetime, timezone, timedelta
from google import genai
from google.genai import types

JSON_PATH = "scholarships.json"
IST = timezone(timedelta(hours=5, minutes=30))
TODAY_IST = datetime.now(IST)
TODAY_STR = TODAY_IST.strftime("%d %b %Y")

BLOCKED_DOMAINS = (
    "google.com", "buddy4study.com", "scholarships.com",
    "fastweb.com", "chegg.com", "shiksha.com", "collegedunia.com"
)

def load_data():
    with open(JSON_PATH, "r", encoding="utf-8") as f:
        return json.load(f)

def save_data(data):
    with open(JSON_PATH, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
        f.write("\n")

def verify_official_url(url: str) -> bool:
    """Tollgate: Ensures URL is HTTPS, non-aggregator, and resolves on a live server."""
    try:
        parsed = urlparse(url.strip())
        if parsed.scheme != "https" or not parsed.netloc:
            return False
        host = parsed.netloc.lower()
        if any(bad in host for bad in BLOCKED_DOMAINS):
            return False
        if "search?" in url.lower() or "q=" in url.lower():
            return False

        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            },
            method="GET",
        )
        with urllib.request.urlopen(req, timeout=12) as resp:
            return 200 <= resp.status < 400
    except urllib.error.HTTPError as e:
        # Many university/govt portals (Oxford, Cambridge, etc.) return 403 to cloud runner IPs while still being valid live pages
        return e.code == 403
    except Exception:
        return False
def contains_forbidden_claims(text: str) -> bool:
    """Tollgate: Prevents unverified hype words unless strictly warranted."""
    return "guaranteed" in text.lower()

def auto_archive_expired(items):
    """Deterministic tollgate: archives any 'open' item whose 'Closes <Date>' in cycleLabel has passed."""
    today = TODAY_IST.date()
    date_patterns = [
        (r"Closes\s+(\d{1,2}\s+[A-Za-z]{3,9}\s+\d{4})", ("%d %b %Y", "%d %B %Y")),
        (r"Closes\s+([A-Za-z]{3,9}\s+\d{1,2},?\s+\d{4})", ("%b %d, %Y", "%B %d, %Y", "%b %d %Y", "%B %d %Y")),
    ]

    for item in items:
        if item.get("status") != "open":
            continue
        label = item.get("cycleLabel", "")
        for pattern, fmts in date_patterns:
            m = re.search(pattern, label, re.IGNORECASE)
            if not m:
                continue
            raw_date = m.group(1).strip()
            parsed = None
            for fmt in fmts:
                try:
                    parsed = datetime.strptime(raw_date, fmt).date()
                    break
                except ValueError:
                    continue
            if parsed and parsed < today:
                item["status"] = "archived"
                item["cycleLabel"] = f"Closed (Prev. Cycle: {parsed.strftime('%b %Y')})"
                print(f"Auto-archived expired entry: {item.get('title')} (closed {parsed})")
            break
    return items

def main():
    api_key = os.environ.get("GEMINI_API_KEY")
    if not api_key:
        raise RuntimeError("Missing GEMINI_API_KEY secret.")

    client = genai.Client(api_key=api_key)
    existing = load_data()
    existing_map = {item["id"]: item for item in existing}

    prompt = f"""
Today's date in India (IST) is {TODAY_STR}.
You are updating the scholarship database for Aurevia InternZone (serving Indian students across School Class 11–12, Undergraduate, Master's, and Doctoral/PhD levels).

CURRENT DATABASE (scholarships.json):
{json.dumps(existing, ensure_ascii=False)}

=== PART A: VERIFY & ARCHIVE EXPIRED ENTRIES ===
Check every existing entry in CURRENT DATABASE currently marked "status": "open" or "upcoming".
Verify via Google Search whether the application deadline for the current cycle has passed as of {TODAY_STR}.
- If the deadline has passed, keep the entry intact, change "status" to "archived", and set "cycleLabel" to "Closed (Prev. Cycle: <Mon YYYY>)".
- Never delete any existing entry.

=== PART B: DISCOVER NEW VERIFIED SCHOLARSHIPS (UP TO 8 NEW ITEMS) ===
Perform a broad, open-ended Google Search across ALL available funding sources worldwide and in India—including individual universities, national government ministries, bilateral embassies/cultural agencies, research councils, and recognized non-profit foundations. Do NOT limit yourself to only a few famous flagship scholarships; include lesser-known university-specific, departmental, and national merit or research awards.

Find scholarships, fellowships, or funded study awards that:
1. Accept Indian nationals across ALL levels: School ("school"), Undergraduate ("ug"), Master's ("pg"), or Doctoral ("phd")—actively seeking a strong mix of Master's ("pg") and Doctoral ("phd") opportunities alongside School and UG.
2. Have active application windows, rolling cycles, or upcoming intakes within the next 6 months (not yet passed as of {TODAY_STR}).
3. Are NOT already present in CURRENT DATABASE.
4. Include partially funded, tuition-waiver, stipend-only, and full-funding programs—labelled strictly per the official page.

STRICT VERIFICATION RULES (MUST FOLLOW):
- Use ONLY the host's own official page for facts. Links must be direct official URLs, never Google search links or third-party scholarship aggregators.
- Mark "verified": true ONLY if you verified the host's official page in this run; otherwise mark "verified": false.
- Skip programs restricted to non-Indian nationalities, programs whose first-step/nomination deadline has already passed, and programs closed for the current cycle.
- Do NOT use "fully funded", "free", or "guaranteed" in the description unless the official page explicitly uses those exact words.
- Convert every deadline accurately to IST.

Return ONLY valid JSON in this exact structure:
{{
  "updated_existing": [ ...all existing items in original order, with only status/cycleLabel updated if archived... ],
  "new_candidates": [
    {{
      "verified": true,
      "id": "unique-lowercase-hyphen-slug-year",
      "title": "Official Scholarship Name",
      "org": "Host / Funding Organization",
      "region": "india" or "abroad",
      "regionLabel": "Study in India" or "Study Abroad",
      "grade": "school" or "ug" or "pg" or "phd" or "all",
      "gradeLabel": "Class 11–12" or "Undergraduate (UG)" or "Master's (PG)" or "Doctoral (PhD)" or "Multi-Level",
      "cycleLabel": "Open Now • Closes DD Mon YYYY (IST)" or "Upcoming • Opens Mon YYYY",
      "status": "open" or "upcoming",
      "desc": "1–2 sentence factual summary stating exact funding as stated on official page, academic field, Indian eligibility, and key condition.",
      "url": "https://direct-official-url",
      "cta": "View Official Portal →"
    }}
  ]
}}
"""

    response = client.models.generate_content(
        model="gemini-3.5-flash-lite",
        contents=prompt,
        config=types.GenerateContentConfig(
            tools=[{"google_search": {}}],
            temperature=0.1,
        ),
    )

    raw_text = response.text.strip()
    match = re.search(r"\{.*\}", raw_text, re.DOTALL)
    if not match:
        raise ValueError("Model response did not contain valid JSON.")

    payload = json.loads(match.group(0))
    updated_existing = payload.get("updated_existing", [])
    new_candidates = payload.get("new_candidates", [])

    # Tollgate 1: Guarantee all original entries are preserved
    if {item["id"] for item in updated_existing} != set(existing_map.keys()):
        raise ValueError("Safety abort: existing scholarship IDs were altered or dropped.")

    required_keys = {
        "id", "title", "org", "region", "regionLabel",
        "grade", "gradeLabel", "status", "cycleLabel", "desc", "url", "cta"
    }

    approved_new = []
    seen_ids = set(existing_map.keys())

    for cand in new_candidates:
        if not isinstance(cand, dict):
            continue
        if cand.get("verified") is not True:
            print(f"Rejected unverified candidate: {cand.get('title')}")
            continue

        cand.pop("verified", None)

        if not required_keys.issubset(cand.keys()):
            print(f"Rejected schema mismatch: {cand.get('title')}")
            continue

        if cand["id"] in seen_ids:
            continue

        if contains_forbidden_claims(cand["desc"]):
            print(f"Rejected forbidden phrasing in: {cand.get('title')}")
            continue

        if not verify_official_url(cand["url"]):
            print(f"Rejected unreachable or non-official URL: {cand.get('url')}")
            continue

        seen_ids.add(cand["id"])
        approved_new.append(cand)

    final_data = auto_archive_expired(approved_new + updated_existing)
    save_data(final_data)
    print(f"Sync complete on {TODAY_STR}: {len(approved_new)} verified additions, {len(final_data)} total records.")

if __name__ == "__main__":
    main()
