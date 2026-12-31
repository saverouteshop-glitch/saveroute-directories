import html
import json
import os
import re
import time
import urllib.parse
import requests

OUTPUT_DIRS = ["data", "data/grocery"]
ATP_LATEST_URL = urllib.parse.urlunparse(("https", "alltheplaces-data.openaddresses.io", "/runs/latest.json", "", "", ""))
SL_BASE = urllib.parse.urlunparse(("https", "https://storelocators.com", "/store-lists", "", "", ""))
TIMEOUT = (10, 15)

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,application/json;q=0.8,*/*;q=0.7",
    "Accept-Language": "en-CA,en;q=0.9",
}

BRANDS = [
    {
        "slug": "sobeys",
        "brand_name": "Sobeys",
        "directory_urls": [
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
        ],
        "spider_keywords": ("sobeys", "empire"),
        "name_keywords": ("sobeys",),
        "exclude_keywords": ("sobeys liquor", "sobeys pharmacy", "sobeys express"),
    },
    {
        "slug": "foodland",
        "brand_name": "Foodland",
        "directory_urls": [
            f"{SL_BASE}/foodland",
            f"{SL_BASE}/foodland/ontario",
            f"{SL_BASE}/foodland/nova-scotia",
            f"{SL_BASE}/foodland/new-brunswick",
            f"{SL_BASE}/foodland/newfoundland-and-labrador",
            f"{SL_BASE}/foodland/prince-edward-island",
        ],
        "spider_keywords": ("foodland", "sobeys", "empire"),
        "name_keywords": ("foodland",),
        "exclude_keywords": ("foodland liquor",),
    },
]

PROVINCE_MAP = {
    "ALBERTA": "AB",
    "BRITISH COLUMBIA": "BC",
    "COLOMBIE-BRITANNIQUE": "BC",
    "MANITOBA": "MB",
    "NEW BRUNSWICK": "NB",
    "NOUVEAU-BRUNSWICK": "NB",
    "NEWFOUNDLAND AND LABRADOR": "NL",
    "TERRE-NEUVE-ET-LABRADOR": "NL",
    "NOVA SCOTIA": "NS",
    "NOUVELLE-ÉCOSSE": "NS",
    "NORTHWEST TERRITORIES": "NT",
    "NUNAVUT": "NU",
    "ONTARIO": "ON",
    "PRINCE EDWARD ISLAND": "PE",
    "ÎLE-DU-PRINCE-ÉDOUARD": "PE",
    "QUEBEC": "QC",
    "QUÉBEC": "QC",
    "SASKATCHEWAN": "SK",
    "YUKON": "YT",
}
PROVINCE_CODES = set(PROVINCE_MAP.values())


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


def fetch_directory_rows(urls: list[str]) -> list[dict]:
    rows, seen = [], set()
    for url in urls:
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
            if prov not in PROVINCE_CODES:
                continue
            key = f"{postal}-{cells[1].strip().lower()}"
            if key in seen:
                continue
            seen.add(key)
            lat_m = re.search(r'data-lat=["\']([0-9\.\-]+)["\']', tr)
            lng_m = re.search(r'data-lng=["\']([0-9\.\-]+)["\']', tr)
            rows.append({
                "name": cells[0].strip(),
                "address": cells[1].strip(),
                "street_num": extract_street_number(cells[1]),
                "city": cells[2].strip(),
                "province": prov,
                "postal": postal,
                "phone": format_phone(cells[6]),
                "hours": format_hours(cells[7] if len(cells) > 7 else ""),
                "lat": round(float(lat_m.group(1)), 6) if lat_m else 0.0,
                "lng": round(float(lng_m.group(1)), 6) if lng_m else 0.0,
            })
    return rows


def fetch_from_alltheplaces_stats(brand: dict) -> list[dict]:
    latest = requests.get(ATP_LATEST_URL, headers=HEADERS, timeout=TIMEOUT).json()
    run_base = latest.get("output_url", "").rsplit("/", 1)[0]
    stats_url = latest.get("stats_url") or f"{run_base}/stats.json"
    s_resp = requests.get(stats_url, headers=HEADERS, timeout=TIMEOUT)
    results = (s_resp.json().get("results") if isinstance(s_resp.json(), dict) else s_resp.json()) if s_resp.ok else []
    spider_names = [
        e.get("spider") or e.get("name") or ""
        for e in (results if isinstance(results, list) else [])
        if any(k in (e.get("spider") or e.get("name") or "").lower() for k in brand["spider_keywords"])
    ]
    records, seen = [], set()
    for spider in dict.fromkeys(spider_names):
        try:
            g_resp = requests.get(f"{run_base}/output/{spider}.geojson", headers=HEADERS, timeout=TIMEOUT)
            if not g_resp.ok or not g_resp.text.strip():
                continue
            geojson = g_resp.json()
        except Exception:
            continue
        for feat in geojson.get("features", []):
            props = feat.get("properties") or {}
            coords = (feat.get("geometry") or {}).get("coordinates") or []
            if len(coords) < 2:
                continue
            prov = normalize_province(props.get("addr:state") or "")
            if prov not in PROVINCE_CODES:
                continue
            raw_name = (props.get("name") or props.get("brand") or "").strip()
            low_name = raw_name.lower()
            if not any(k in low_name for k in brand["name_keywords"]) or any(ex in low_name for ex in brand["exclude_keywords"]):
                continue
            ref = str(props.get("ref") or f"{coords[1]},{coords[0]}")
            if ref in seen:
                continue
            seen.add(ref)
            records.append({
                "id": f"atp-{brand['slug']}-{ref}",
                "store_number": str(props.get("ref") or ""),
                "name": raw_name or brand["brand_name"],
                "brand": brand["brand_name"],
                "category": "Grocery",
                "address": (props.get("addr:street_address") or "").strip(),
                "city": (props.get("addr:city") or "").strip(),
                "province": prov,
                "postal_code": (props.get("addr:postcode") or "").strip(),
                "phone": format_phone(props.get("phone") or ""),
                "opening_hours": format_hours(props.get("opening_hours") or ""),
                "website": (props.get("website") or "").strip(),
                "lat": round(float(coords[1]), 6),
                "lng": round(float(coords[0]), 6),
                "source": "AllThePlaces",
            })
    return records


def build_brand_records(brand: dict) -> list[dict]:
    atp_records = fetch_from_alltheplaces_stats(brand)
    dir_rows = fetch_directory_rows(brand["directory_urls"])
    if atp_records:
        for rec in atp_records:
            rec_postal = (rec.get("postal_code") or "").replace(" ", "").upper()
            rec_num = extract_street_number(rec.get("address") or "")
            rec_city = (rec.get("city") or "").strip().lower()
            rec_prov = (rec.get("province") or "").strip().upper()
            match = next((r for r in dir_rows if rec_postal and r["postal"] == rec_postal), None)
            if not match:
                match = next(
                    (r for r in dir_rows if r["province"] == rec_prov and r["city"].lower() == rec_city and rec_num and r["street_num"] == rec_num),
                    None,
                )
            if match:
                if match["phone"]:
                    rec["phone"] = match["phone"]
                if match["hours"]:
                    rec["opening_hours"] = match["hours"]
        return atp_records
    fallback_records = []
    for idx, row in enumerate(dir_rows, start=1):
        if any(ex in row["name"].lower() for ex in brand["exclude_keywords"]):
            continue
        fallback_records.append({
            "id": f"{brand['slug']}-{row['postal'].lower()}-{idx}",
            "store_number": "",
            "name": row["name"] or f"{brand['brand_name']} {row['city']}",
            "brand": brand["brand_name"],
            "category": "Grocery",
            "address": row["address"],
            "city": row["city"],
            "province": row["province"],
            "postal_code": f"{row['postal'][:3]} {row['postal'][3:]}",
            "phone": row["phone"],
            "opening_hours": row["hours"],
            "website": "",
