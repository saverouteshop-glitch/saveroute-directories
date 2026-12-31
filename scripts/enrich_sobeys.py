from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import os
import re
import time
import urllib.parse
import requests

SOBEYS_PATH = "data/grocery/sobeys-businesses.json"
JINA_PREFIX = "https://jina.ai"
YP_BASE = "https://yellowpages.ca"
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

def enrich_single_store(session: requests.Session, rec: dict) -> None:
    if rec.get("phone") and rec.get("opening_hours"):
        return

    name = (rec.get("branch_name") or rec.get("business") or "Sobeys").strip()
    city = (rec.get("city") or "").strip()
    prov = (rec.get("province") or "").strip()
    address = (rec.get("address") or "").strip()
    street_num = extract_street_number(address)
    postal = (rec.get("postal_code") or "").replace(" ", "").upper()

    # 1. Try official sobeys.com page first if present
    src = (rec.get("source_url") or "").strip()
    if "sobeys.com" in src and "/stores/" in src:
        clean_url = src.split(";")[0].split("?")[0]
        try:
            resp = session.get(f"{JINA_PREFIX}{clean_url}", timeout=TIMEOUT)
            if resp.ok and len(resp.text) > 300:
                clean = re.sub(r"\s+", " ", resp.text)
                if not rec.get("phone"):
                    pm = re.search(r"(?:Phone|Tel)[:\s]*\+?1?[\s\-\.\(\)]*(\d{3}[\s\-\.\)]*\d{3}[\s\-\.]*\d{4})", clean, flags=re.I)
                    if pm:
                        rec["phone"] = format_phone(pm.group(1))
                if not rec.get("opening_hours"):
                    hrs = parse_hours_from_text(clean)
                    if hrs:
                        rec["opening_hours"] = hrs
        except Exception:
            pass

    if rec.get("phone") and rec.get("opening_hours"):
        return

    # 2. Query YellowPages.ca via Jina Reader proxy
    q_what = urllib.parse.quote(name)
    q_where = urllib.parse.quote(f"{city} {prov}".strip())
    yp_url = f"{YP_BASE}/{q_what}/{q_where}"
    try:
        resp = session.get(f"{JINA_PREFIX}{yp_url}", timeout=TIMEOUT)
        if not resp.ok or len(resp.text) < 300:
            return
    except Exception:
        return

    lines = resp.text.splitlines()
    for idx, line in enumerate(lines):
        low = line.lower()
        if "sobeys" not in low:
            continue
        window = " ".join(lines[max(0, idx - 1):min(len(lines), idx + 12)])
        win_compact_pc = re.sub(r"\s+", "", window).upper()

        matched = False
        if postal and postal in win_compact_pc:
            matched = True
        elif street_num and re.search(rf"\b{re.escape(street_num)}\b", window):
            matched = True

        if not matched:
            continue

        if not rec.get("phone"):
            pm = re.search(r"(\d{3}[\-\.\s]\d{3}[\-\.\s]\d{4})", window)
            if pm:
                rec["phone"] = format_phone(pm.group(1))

        if not rec.get("opening_hours"):
            hrs = parse_hours_from_text(window)
            if hrs:
                rec["opening_hours"] = hrs

        if rec.get("phone"):
            break

def main() -> None:
    if not os.path.exists(SOBEYS_PATH):
        raise FileNotFoundError(f"Missing {SOBEYS_PATH}")

    with open(SOBEYS_PATH, "r", encoding="utf-8") as f:
        records = json.load(f)

    for rec in records:
        rec.setdefault("opening_hours", "")
        if rec.get("phone"):
            rec["phone"] = format_phone(rec["phone"])

    with requests.Session() as session:
        session.headers.update(HEADERS)
        with ThreadPoolExecutor(max_workers=5) as pool:
            futures = [pool.submit(enrich_single_store, session, r) for r in records]
            for fut in as_completed(futures):
                fut.result()

    phones = sum(1 for r in records if r.get("phone"))
    hours = sum(1 for r in records if r.get("opening_hours"))
    print(f"Sobeys enriched: {len(records)} stores | {phones} phones | {hours} hours", flush=True)

    with open(SOBEYS_PATH, "w", encoding="utf-8") as f:
        json.dump(records, f, indent=2, ensure_ascii=False)
    time.sleep(1)

if __name__ == "__main__":
    main()
