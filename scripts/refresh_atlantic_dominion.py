import html
import json
import os
import re
import time
import requests

OUTPUT_DIRS = ["data", "data/grocery"]
ATP_LATEST_URL = "https://" + "alltheplaces-data.openaddresses.io/runs/latest.json"

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,application/json;q=0.8,*/*;q=0.7",
    "Accept-Language": "en-CA,en;q=0.9",
}

BRANDS = [
    {
        "slug": "atlantic-superstore",
        "brand_name": "Atlantic Superstore",
        "directory_url": "https://" + "www.storelocators.com/store-lists/real_atlantic_superstore",
        "provinces": {"NB", "NS", "PE"},
        "keywords": ("atlantic superstore", "superstore"),
    },
    {
        "slug": "dominion",
        "brand_name": "Dominion",
        "directory_url": "https://" + "www.storelocators.com/store-lists/dominion/newfoundland-and-labrador",
        "provinces": {"NL"},
        "keywords": ("dominion",),
    },
]

PROVINCE_MAP = {
    "NEW BRUNSWICK": "NB",
    "NOUVEAU-BRUNSWICK": "NB",
    "NOVA SCOTIA": "NS",
    "NOUVELLE-ÉCOSSE": "NS",
    "PRINCE EDWARD ISLAND": "PE",
    "ÎLE-DU-PRINCE-ÉDOUARD": "PE",
    "NEWFOUNDLAND AND LABRADOR": "NL",
    "TERRE-NEUVE-ET-LABRADOR": "NL",
}


def normalize_province(raw: str) -> str:
    val = (raw or "").strip().upper()
    return PROVINCE_MAP.get(val, val)


def format_phone(raw_phone: str) -> str:
    digits = re.sub(r"\D", "", raw_phone or "")
    if len(digits) == 11 and digits.startswith("1"):
        digits = digits[1:]
    if len(digits) == 10:
        return f"{digits[:3]}-{digits[3:6]}-{digits[6:]}"
    return (raw_phone or "").strip()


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


def fetch_directory_rows(url: str) -> list[dict]:
    resp = requests.get(url, headers=HEADERS, timeout=30)
    resp.raise_for_status()

    rows = []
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
        rows.append({
            "street_num": extract_street_number(cells[1]),
            "city": cells[2].strip().lower(),
            "province": normalize_province(cells[3]),
            "postal": postal,
            "phone": format_phone(cells[6]),
            "hours": format_hours(cells[7] if len(cells) > 7 else ""),
        })
    return rows


def enrich_records(records: list, directory_url: str) -> list:
    for rec in records:
        rec.setdefault("opening_hours", "")

    dir_rows = fetch_directory_rows(directory_url)
    for rec in records:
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
            if match["phone"]:
                rec["phone"] = match["phone"]
            if match["hours"]:
                rec["opening_hours"] = match["hours"]

    return records


def fetch_from_alltheplaces_stats(brand: dict) -> list:
    latest = requests.get(ATP_LATEST_URL, headers=HEADERS, timeout=30).json()
    run_base = latest.get("output_url", "").rsplit("/", 1)[0]
    stats_url = latest.get("stats_url") or f"{run_base}/stats.json"
    s_resp = requests.get(stats_url, headers=HEADERS, timeout=30)
    results = (s_resp.json().get("results") if isinstance(s_resp.json(), dict) else s_resp.json()) if s_resp.ok else []

    spider_names = [
        e.get("spider") or e.get("name") or ""
        for e in (results if isinstance(results, list) else [])
        if any(k in (e.get("spider") or e.get("name") or "").lower() for k in ("loblaw", "superstore", "dominion", "newfoundland", "atlantic"))
    ]

    records, seen = [], set()
    for spider in dict.fromkeys(spider_names):
        try:
            g_resp = requests.get(f"{run_base}/output/{spider}.geojson", headers=HEADERS, timeout=60)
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
            if prov not in brand["provinces"]:
                continue
            raw_name = (props.get("name") or props.get("brand") or "").strip()
            if not any(k in raw_name.lower() for k in brand["keywords"]):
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
                "opening_hours": (props.get("opening_hours") or "").strip(),
                "website": (props.get("website") or "").strip(),
                "lat": round(float(coords[1]), 6),
                "lng": round(float(coords[0]), 6),
                "source": "AllThePlaces",
            })
    return records


def main() -> None:
    for out_dir in OUTPUT_DIRS:
        os.makedirs(out_dir, exist_ok=True)
    for brand in BRANDS:
        records = fetch_from_alltheplaces_stats(brand)
        if not records:
            raise RuntimeError(f"0 records fetched for {brand['brand_name']}; aborting.")
        records = enrich_records(records, brand["directory_url"])
        phones = sum(1 for r in records if r.get("phone"))
        hours = sum(1 for r in records if r.get("opening_hours"))
        print(f"{brand['brand_name']}: {len(records)} stores | {phones} phones | {hours} hours")
        records.sort(key=lambda r: (r["province"], r["city"], r["address"]))
        for out_dir in OUTPUT_DIRS:
            out_path = os.path.join(out_dir, f"{brand['slug']}-businesses.json")
            with open(out_path, "w", encoding="utf-8") as f:
                json.dump(records, f, indent=2, ensure_ascii=False)
        time.sleep(1)


if __name__ == "__main__":
    main()
