from concurrent.futures import ThreadPoolExecutor, as_completed
import glob
import json
import os
import re
import time
import urllib.parse
import requests

JINA_PREFIX = urllib.parse.urlunparse(("https", "r.jina.ai", "/", "", "", ""))
YP_BASE = urllib.parse.urlunparse(("https", "www.yellowpages.ca", "/search/si/1", "", "", ""))
TIMEOUT = (10, 25)

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Accept": "text/plain,text/html,*/*;q=0.8",
    "Accept-Language": "en-CA,en;q=0.9",
}

def format_phone(raw_phone: str) -> str:
    digits = re.sub(r"\D", "", raw_phone or "")
    if len(digits) == 11 and digits.startswith("1"):
        digits = digits[1:]
    return f"{digits[:3]}-{digits[3:6]}-{digits[6:]}" if len(digits) == 10 else (raw_phone or "").strip()

def extract_street_number(address: str) -> str:
    m = re.search(r"\b(\d{1,6})\b", address or "")
    return m.group(1) if m else ""

def parse_hours_from_text(text: str) -> str:
    day_pairs = re.findall(
        r"\b(Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday|Mon|Tue|Wed|Thu|Fri|Sat|Sun)\b[\s:\-\|]*([0-9]{1,2}:[0-9]{2}\s*(?:[ap]\.?m\.?|[AP]M)\s*(?:to|-|–|—)\s*[0-9]{1,2}:[0-9]{2}\s*(?:[ap]\.?m\.?|[AP]M)|Closed)",
        text,
        flags=re.I,
    )
    if not day_pairs:
        return ""
    seen_d = {}
    for d, h in day_pairs:
        k = d[:3].capitalize()
        if k not in seen_d:
            seen_d[k] = re.sub(r"\s+", " ", h).strip()
    return "; ".join(f"{k}: {v}" for k, v in seen_d.items())

def enrich_record(session: requests.Session, rec: dict) -> bool:
    rec.setdefault("opening_hours", "")
    if rec.get("phone"):
        rec["phone"] = format_phone(rec["phone"])

    if rec.get("phone") and rec.get("opening_hours"):
        return False

    brand = (rec.get("branch_name") or rec.get("business") or rec.get("brand") or rec.get("name") or "").strip()
    city = (rec.get("city") or "").strip()
    prov = (rec.get("province") or "").strip()
    address = (rec.get("address") or "").strip()
    street_num = extract_street_number(address)
    postal = (rec.get("postal_code") or "").replace(" ", "").upper()

    if not (brand and city):
        return False

    q_what = urllib.parse.quote(brand)
    q_where = urllib.parse.quote(f"{city} {prov}".strip())
    yp_url = f"{YP_BASE}/{q_what}/{q_where}"

    try:
        resp = session.get(f"{JINA_PREFIX}{yp_url}", timeout=TIMEOUT)
        if not resp.ok or len(resp.text) < 300:
            return False
    except Exception:
        return False

    brand_token = re.split(r"[\s\-/]+", brand.lower())[0]
    lines = resp.text.splitlines()
    changed = False

    for idx, line in enumerate(lines):
        if brand_token and brand_token not in line.lower():
            continue
        window = " ".join(lines[max(0, idx - 1):min(len(lines), idx + 12)])
        win_compact_pc = re.sub(r"\s+", "", window).upper()

        matched = bool(postal and postal in win_compact_pc) or bool(
            street_num and re.search(rf"\b{re.escape(street_num)}\b", window)
        )
        if not matched:
            continue

        if not rec.get("phone"):
            pm = re.search(r"(\d{3}[\-\.\s]\d{3}[\-\.\s]\d{4})", window)
            if pm:
                rec["phone"] = format_phone(pm.group(1))
                changed = True

        if not rec.get("opening_hours"):
            hrs = parse_hours_from_text(window)
            if hrs:
                rec["opening_hours"] = hrs
                changed = True

        if rec.get("phone") and rec.get("opening_hours"):
            break

    return changed

def main() -> None:
    files = sorted(
        set(glob.glob("data/*-businesses.json") + glob.glob("data/*/*-businesses.json"))
    )
    # Skip multi-part SDM chunks if sdm-businesses.json is handled separately
    files = [f for f in files if not re.search(r"sdm-businesses-\d+\.json$", f)]

    print(f"Found {len(files)} directory JSON files to check.", flush=True)

    with requests.Session() as session:
        session.headers.update(HEADERS)

        for path in files:
            try:
                with open(path, "r", encoding="utf-8") as f:
                    records = json.load(f)
            except Exception as exc:
                print(f"Skipping {path}: {exc}", flush=True)
                continue

            if not isinstance(records, list) or not records:
                continue

            before_phones = sum(1 for r in records if r.get("phone"))
            before_hours = sum(1 for r in records if r.get("opening_hours"))

            with ThreadPoolExecutor(max_workers=5) as pool:
                futures = [pool.submit(enrich_record, session, r) for r in records]
                for fut in as_completed(futures):
                    fut.result()

            after_phones = sum(1 for r in records if r.get("phone"))
            after_hours = sum(1 for r in records if r.get("opening_hours"))

            if after_phones > before_phones or after_hours > before_hours:
                with open(path, "w", encoding="utf-8") as f:
                    json.dump(records, f, indent=2, ensure_ascii=False)
                print(
                    f"Updated {path}: phones {before_phones}->{after_phones}/{len(records)} | "
                    f"hours {before_hours}->{after_hours}/{len(records)}",
                    flush=True,
                )
            else:
                print(
                    f"No new data for {path}: phones {after_phones}/{len(records)} | "
                    f"hours {after_hours}/{len(records)}",
                    flush=True,
                )

            time.sleep(0.5)

if __name__ == "__main__":
    main()
