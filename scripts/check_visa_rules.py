"""Weekly watchdog that monitors official immigration/visa pages for rule updates.

Does NOT auto-edit live calculator formulas. Instead, compares extracted page
metadata/headings against data/rules_snapshot.json and writes a concise report
for GitHub Actions to open an Issue only when something actually changes.
"""
import hashlib
import json
import pathlib
import re
import sys
import urllib.request
from datetime import datetime, timezone

ROOT = pathlib.Path(__file__).resolve().parent.parent
SNAPSHOT_PATH = ROOT / "data" / "rules_snapshot.json"
REPORT_PATH = ROOT / "data" / "rules_diff_report.md"

SOURCES = [
    {
        "id": "ircc_express_entry_changes",
        "name": "IRCC Express Entry Changes (CRS rules)",
        "url": "https://www.canada.ca/en/immigration-refugees-citizenship/services/immigrate-canada/express-entry/changes.html",
        "affects": "crs-calculator.html",
    },
    {
        "id": "ircc_crs_criteria",
        "name": "IRCC CRS Criteria Table",
        "url": "https://www.canada.ca/en/immigration-refugees-citizenship/services/immigrate-canada/express-entry/check-score/crs-criteria.html",
        "affects": "crs-calculator.html",
    },
    {
        "id": "eu_etias_launch",
        "name": "EU Official ETIAS Information",
        "url": "https://travel-europe.europa.eu/etias_en",
        "affects": "Schengen guides & calculators",
    },
    {
        "id": "eu_ees_launch",
        "name": "EU Official Entry/Exit System (EES)",
        "url": "https://travel-europe.europa.eu/ees_en",
        "affects": "Schengen 90/180 calculator & guides",
    },
    {
        "id": "uscis_i90",
        "name": "USCIS Form I-90 (Green Card Renewal)",
        "url": "https://www.uscis.gov/i-90",
        "affects": "green-card-renewal-calculator.html",
    },
]


def fetch_page(url: str) -> str:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "GlobalVisaMath-RuleWatchdog/1.0 (+https://www.globalvisamath.com)",
            "Accept": "text/html,application/xhtml+xml",
        },
    )
    with urllib.request.urlopen(req, timeout=25) as resp:
        return resp.read().decode("utf-8", errors="replace")


def extract_signal(html: str) -> dict:
    # Strip scripts/styles so dynamic tokens/nonces don't cause false positives
    cleaned = re.sub(r"<(script|style|noscript)[^>]*>[\s\S]*?</\1>", " ", html, flags=re.I)
    title_m = re.search(r"<title[^>]*>([\s\S]*?)</title>", cleaned, flags=re.I)
    title = " ".join(title_m.group(1).split()) if title_m else ""

    # Capture official date-modified metadata where published
    mod_patterns = [
        r'name="dcterms\.modified"\s+content="([^"]+)"',
        r'property="article:modified_time"\s+content="([^"]+)"',
        r'Date modified:\s*</dt>\s*<dd[^>]*>\s*<time[^>]*>([^<]+)</time>',
        r'Last Reviewed/Updated:\s*</span>\s*<time[^>]*>([^<]+)</time>',
    ]
    modified = ""
    for pat in mod_patterns:
        m = re.search(pat, cleaned, flags=re.I)
        if m:
            modified = " ".join(m.group(1).split())
            break

    # Extract h1-h3 headings to summarize substantive content structure
    headings = []
    for hm in re.finditer(r"<h[1-3][^>]*>([\s\S]*?)</h[1-3]>", cleaned, flags=re.I):
        text = re.sub(r"<[^>]+>", " ", hm.group(1))
        text = " ".join(text.split())
        if text and len(text) >= 4:
            headings.append(text)
    headings = headings[:25]

    fingerprint_input = json.dumps(
        {"title": title, "modified": modified, "headings": headings},
        sort_keys=True,
    )
    digest = hashlib.sha256(fingerprint_input.encode("utf-8")).hexdigest()[:16]
    return {
        "title": title,
        "modified": modified,
        "headings": headings,
        "digest": digest,
    }


def main() -> int:
    previous = {}
    if SNAPSHOT_PATH.exists():
        try:
            previous = json.loads(SNAPSHOT_PATH.read_text(encoding="utf-8"))
        except Exception:
            previous = {}

    updated = dict(previous)
    changes = []
    errors = []

    for src in SOURCES:
        sid = src["id"]
        try:
            html = fetch_page(src["url"])
            sig = extract_signal(html)
            prev_sig = previous.get(sid)
            if prev_sig is None:
                # Baseline capture — store without alerting noise on day 1
                updated[sid] = {**sig, "url": src["url"], "checked_at": datetime.now(timezone.utc).isoformat()}
            elif prev_sig.get("digest") != sig["digest"]:
                changes.append((src, prev_sig, sig))
                updated[sid] = {**sig, "url": src["url"], "checked_at": datetime.now(timezone.utc).isoformat()}
            else:
                updated[sid]["checked_at"] = datetime.now(timezone.utc).isoformat()
        except Exception as exc:
            errors.append((src, str(exc)))

    SNAPSHOT_PATH.parent.mkdir(parents=True, exist_ok=True)
    SNAPSHOT_PATH.write_text(json.dumps(updated, indent=2) + "\n", encoding="utf-8")

    if changes:
        lines = [
            "# Official Visa / Immigration Rule Change Detected",
            "",
            f"Checked at `{datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}`.",
            "Review the official pages below and update GlobalVisaMath calculators manually if scoring/timelines changed:",
            "",
        ]
        for src, prev_sig, new_sig in changes:
            lines.append(f"## {src['name']}")
            lines.append(f"- **Official URL:** {src['url']}")
            lines.append(f"- **Affects:** `{src['affects']}`")
            if prev_sig.get("modified") != new_sig.get("modified"):
                lines.append(f"- **Date modified:** `{prev_sig.get('modified') or 'none'}` -> `{new_sig.get('modified') or 'none'}`")
            prev_h = set(prev_sig.get("headings") or [])
            new_h = set(new_sig.get("headings") or [])
            added = sorted(new_h - prev_h)
            removed = sorted(prev_h - new_h)
            if added:
                lines.append(f"- **New headings:** {', '.join(added[:8])}")
            if removed:
                lines.append(f"- **Removed headings:** {', '.join(removed[:8])}")
            lines.append("")
        if errors:
            lines.append("## Fetch warnings")
            for src, err in errors:
                lines.append(f"- {src['name']}: `{err}`")
        REPORT_PATH.write_text("\n".join(lines) + "\n", encoding="utf-8")
        print(f"CHANGES_DETECTED={len(changes)}")
    else:
        if REPORT_PATH.exists():
            REPORT_PATH.unlink()
        print("CHANGES_DETECTED=0")
        if errors:
            for src, err in errors:
                print(f"WARN {src['id']}: {err}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
