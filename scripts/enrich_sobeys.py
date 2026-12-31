from concurrent.futures import ThreadPoolExecutor, as_completed
import html
import json
import os
import re
import time
import urllib.parse
import requests

SOBEYS_PATH = "data/grocery/sobeys-businesses.json"
SL_BASE = urllib.parse.urlunparse(("https", "https://storelocators.com", "/store-lists", "", "", ""))
JINA_PREFIX = urllib.parse.urlunparse(("https", "r.jina.ai", "/", "", "", ""))
TIMEOUT = (10, 20)

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-CA,en;q=0.9",
}

DIRECTORY_URLS = [
    f"{SL_BASE}/sobeys",
    f"{SL_BASE}/sobeys/nova-scotia",
    f"{SL_BASE}/sobeys/new-brunswick",
    f"{SL_BASE}/sobeys/prince-edward-island",
    f"{SL_BASE}/sobeys/newfoundland-and-labrador",
    f"{SL_BASE}/sobeys/ontario",
    f"{SL_BASE}/sobeys/manitoba",
    f"{SL_BASE}/sobeys/saskatchewan",
    f"{SL_BASE}/sobeys/alberta",
    f"{SL_BASE}/sobeys/british-columbia",
    f"{SL_BASE}/sobeys-liquor",
    f"{SL_BASE}/sobeys-urban-fresh",
]

PROVINCE_MAP = {
    "ALBERTA": "AB", "BRITISH COLUMBIA": "BC", "COLOMBIE-BRITANNIQUE": "BC",
    "MANITOBA": "MB", "NEW BRUNSWICK": "NB", "NOUVEAU-BRUNSWICK": "NB",
    "NEWFOUNDLAND AND LABRADOR": "NL", "TERRE-NEUVE-ET-LABRADOR": "NL",
    "NOVA SCOTIA": "NS", "NOUVELLE-ÉCOSSE": "NS", "NORTHWEST TERRITORIES": "NT",
    "NUNAVUT": "NU", "ONTARIO": "ON", "PRINCE EDWARD ISLAND": "PE",
    "ÎLE-DU-PRINCE-ÉDOUARD": "PE", "QUEBEC": "QC", "QUÉBEC": "QC",
    "SASKATCHEWAN": "SK", "YUKON": "YT",
}

def normalize_province(raw: str) -> str:
    val = (raw or "").strip().upper()
    return PROVINCE_MAP.get(val, val)

def format_phone(raw_phone: str) -> str:
    digits = re.sub(r"\D", "", raw_phone or "")
    if len(digits) == 11 and digits.startswith("1"):
        digits = digits[1:]
    return f"{digits[:3]}-{digits[3:6]}-{digits[6:]}" if len(digits) == 10 else (raw_phone or "").strip()

def extract_street_number(address: str) -> str:
    m = re.search(r"\b(\d{1,6})\b", address or "")
    return m.group(1) if m else ""

def fetch_directory_rows() -> list[dict]:
    rows, seen = [], set()
    for url in DIRECTORY_URLS:
        try:
            resp = requests.get(url, headers=HEADERS, timeout=TIMEOUT)
            if not resp.ok:
                continue
        except Exception:
            continue
        for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", resp.text, flags=re.S | re.I):
            cells = [
                re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", td))).strip()
                for td in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", tr, flags=re.S | re.I)
            ]
            if len(cells) < 7:
                continue
            postal = cells[4].replace(" ", "").upper()
            if not re.match(r"^[A-Z]\d[A-Z]\d[A-Z]\d$", postal):
                continue
            prov = normalize_province(cells[3])
            key = f"{postal}-{cells[1].strip().lower()}"
            if key in seen:
                continue
            seen.add(key)
            rows.append({
                "street_num": extract_street_number(cells[1]),
                "city": cells[2].strip().lower(),
                "province": prov,
                "postal": postal,
                "phone": format_phone(cells[6]),
            })
    return rows

def fetch_sobeys_page_details(session: requests.Session, rec: dict) -> None:
    src = (rec.get("source_url") or "").strip()
    if "sobeys.com" not in src or "/stores/" not in src:
        return
    clean_url = src.split(";")[0].split("?")[0]
    try:
        resp = session.get(f"{JINA_PREFIX}{clean_url}", timeout=TIMEOUT)
        if not resp.ok or len(resp.text) < 300:
            return
    except Exception:
        return

    text = re.sub(r"\s+", " ", resp.text)
    if not rec.get("phone"):
        p_match = re.search(r"(?:Phone|Tel)[:\s]*\+?1?[\s\-\.\(\)]*(\d{3}[\s\-\.\)]*\d{3}[\s\-\.]*\d{4})", text, flags=re.I)
        if p_match:
            rec["phone"] = format_phone(p_match.group(1))

    day_pairs = re.findall(
        r"\b(Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday|Mon|Tue|Wed|Thu|Fri|Sat|Sun)\b[\s:\-\|]*([0-9]{1,2}:[0-9]{2}\s*(?:[ap]\.?m\.?|[AP]M)\s*(?:to|-|–|—)\s*[0-9]{1,2}:[0-9]{2}\s*(?:[ap]\.?m\.?|[AP]M)|Closed)",
        text,
        flags=re.I,
    )
    if day_pairs:
        seen_d = {}
        for d, h in day_pairs:
            k = d[:3].capitalize()
            if k not in seen_d:
                seen_d[k] = re.sub(r"\s+", " ", h).strip()
        rec["opening_hours"] = "; ".join(f"{k}: {v}" for k, v in seen_d.items())

def main() -> None:
    if not os.path.exists(SOBEYS_PATH):
        raise FileNotFoundError(f"Missing {SOBEYS_PATH}")

    with open(SOBEYS_PATH, "r", encoding="utf-8") as f:
        records = json.load(f)

    dir_rows = fetch_directory_rows()
    print(f"StoreLocators rows fetched: {len(dir_rows)}", flush=True)

    for rec in records:
        rec.setdefault("opening_hours", "")
        if rec.get("phone"):
            rec["phone"] = format_phone(rec["phone"])

        rec_postal = (rec.get("postal_code") or "").replace(" ", "").upper()
        rec_num = extract_street_number(rec.get("address") or "")
        rec_city = (rec.get("city") or "").strip().lower()
        rec_prov = (rec.get("province") or "").strip().upper()

        match = next((r for r in dir_rows if rec_postal and r["postal"] == rec_postal), None)
        if not match:
            match = next(
                (r for r in dir_rows if r["province"] == rec_prov and r["city"] == rec_city and rec_num and r["street_num"] == rec_num),
                None,
            )
        if not match:
            city_matches = [r for r in dir_rows if r["province"] == rec_prov and r["city"] == rec_city]
            if len(city_matches) == 1:
                match = city_matches[0]
        if match and match["phone"] and not rec.get("phone"):
            rec["phone"] = match["phone"]

    with requests.Session() as session:
        session.headers.update(HEADERS)
        with ThreadPoolExecutor(max_workers=6) as pool:
            futures = [pool.submit(fetch_sobeys_page_details, session, r) for r in records]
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
