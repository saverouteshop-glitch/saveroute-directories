import html
import json
import os
import re
import time
import requests

SOBEYS_PATH = "data/grocery/sobeys-businesses.json"
SL_BASE = "https://storelocators.com"
TIMEOUT = (10, 15)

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

def format_hours(raw_hours: str) -> str:
    clean = re.sub(r"\s+", " ", (raw_hours or "")).strip()
    if not clean:
        return ""
    clean = re.sub(r"\s*SatClosed\b", "", clean, flags=re.I)
    clean = re.sub(r"(?<=[0-9APMapm])\s+(?=(?:Sun|Mon|Tue|Wed|Thu|Fri|Sat))", "; ", clean)
    clean = re.sub(r"\b(Sun|Mon|Tue|Wed|Thu|Fri|Sat)(?:–|-)(Sun|Mon|Tue|Wed|Thu|Fri|Sat)(?=\d)", r"\1–\2 ", clean)
    clean = re.sub(r"\b(Sun|Mon|Tue|Wed|Thu|Fri|Sat)(?=\d)", r"\1 ", clean)
    return clean.strip(" ;")

def extract_street_number(address: str) -> str:
    m = re.match(r"^\s*(\d+)", address or "")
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
                "hours": format_hours(cells[7] if len(cells) > 7 else ""),
            })
    return rows

def main() -> None:
    if not os.path.exists(SOBEYS_PATH):
        raise FileNotFoundError(f"Missing {SOBEYS_PATH}")

    with open(SOBEYS_PATH, "r", encoding="utf-8") as f:
        records = json.load(f)

    dir_rows = fetch_directory_rows()
    print(f"Loaded {len(records)} existing Sobeys records and {len(dir_rows)} directory rows", flush=True)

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

        if match:
            if match["phone"] and not rec.get("phone"):
                rec["phone"] = match["phone"]
            if match["hours"] and not rec.get("opening_hours"):
                rec["opening_hours"] = match["hours"]

    phones = sum(1 for r in records if r.get("phone"))
    hours = sum(1 for r in records if r.get("opening_hours"))
    print(f"Sobeys enriched: {len(records)} stores | {phones} phones | {hours} hours", flush=True)

    with open(SOBEYS_PATH, "w", encoding="utf-8") as f:
        json.dump(records, f, indent=2, ensure_ascii=False)
    time.sleep(1)

if __name__ == "__main__":
    main()
