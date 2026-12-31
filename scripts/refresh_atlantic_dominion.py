from concurrent.futures import ThreadPoolExecutor, as_completed
import html
import json
import os
import re
import time
import urllib.parse
import requests

OUTPUT_DIRS = ["data", "data/grocery"]
ATP_LATEST_URL = "https://" + "alltheplaces-data.openaddresses.io/runs/latest.json"
YP_SEARCH_BASE = "https://" + "www.yellowpages.ca/search/si/1"

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,application/json;q=0.8,*/*;q=0.7",
    "Accept-Language": "en-CA,en;q=0.9",
}

BRANDS = [
    {
        "slug": "atlantic-superstore",
        "brand_name": "Atlantic Superstore",
        "yp_query": "Atlantic Superstore",
        "provinces": {"NB", "NS", "PE"},
        "keywords": ("atlantic superstore", "superstore"),
    },
    {
        "slug": "dominion",
        "brand_name": "Dominion",
        "yp_query": "Dominion",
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


def extract_street_number(address: str) -> str:
    m = re.match(r"^\s*(\d+)", address or "")
    return m.group(1) if m else ""


def parse_yp_hours(raw_hours: object) -> str:
    if isinstance(raw_hours, list):
        return "; ".join(str(h).strip() for h in raw_hours if str(h).strip())
    if isinstance(raw_hours, str):
        return raw_hours.strip()
    return ""


def lookup_city_listings(session: requests.Session, brand_query: str, city: str, province: str) -> list[dict]:
    url = f"{YP_SEARCH_BASE}/{urllib.parse.quote(brand_query)}/{urllib.parse.quote(f'{city} {province}')}"
    try:
        resp = session.get(url, timeout=20)
        if not resp.ok or not resp.text.strip():
            return []
    except Exception:
        return []

    listings = []
    for block in re.findall(r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>', resp.text, flags=re.S | re.I):
        try:
            data = json.loads(block.strip())
        except Exception:
            continue
        candidates = data if isinstance(data, list) else [data]
        if isinstance(data, dict) and isinstance(data.get("itemListElement"), list):
            candidates.extend(el["item"] for el in data["itemListElement"] if isinstance(el, dict) and isinstance(el.get("item"), dict))
        for item in candidates:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or "").lower()
            if "superstore" not in name and "dominion" not in name:
                continue
            addr = item.get("address") or {}
            phone = format_phone(str(item.get("telephone") or ""))
            hours = parse_yp_hours(item.get("openingHours"))
            if phone or hours:
                listings.append({
                    "street_num": extract_street_number(str(addr.get("streetAddress") or "")),
                    "postal": str(addr.get("postalCode") or "").replace(" ", "").upper(),
                    "phone": phone,
                    "hours": hours,
                })

    for card in re.findall(r'class="listing__content__wrapper"(.*?)</div>\s*</div>\s*</div>', resp.text, flags=re.S | re.I):
        clean = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", card)))
        if "superstore" not in clean.lower() and "dominion" not in clean.lower():
            continue
        p_match = re.search(r"(\d{3}[\-\.\s]\d{3}[\-\.\s]\d{4})", clean)
        pc_match = re.search(r"\b([A-Z]\d[A-Z]\s*\d[A-Z]\d)\b", clean, re.I)
        num_match = re.search(r"\b(\d{1,5})\s+[A-Za-z]", clean)
        if p_match:
            listings.append({
                "street_num": num_match.group(1) if num_match else "",
                "postal": pc_match.group(1).replace(" ", "").upper() if pc_match else "",
                "phone": format_phone(p_match.group(1)),
                "hours": "",
            })
    return listings


def enrich_all_records(records: list, brand: dict) -> list:
    for rec in records:
        rec.setdefault("opening_hours", "")
    city_keys = sorted({(r["city"], r["province"]) for r in records if r.get("city") and r.get("province")})
    city_cache: dict[tuple[str, str], list[dict]] = {}

    with requests.Session() as session:
        session.headers.update(HEADERS)
        with ThreadPoolExecutor(max_workers=6) as pool:
            future_map = {pool.submit(lookup_city_listings, session, brand["yp_query"], c, p): (c, p) for c, p in city_keys}
            for fut in as_completed(future_map):
                city_cache[future_map[fut]] = fut.result()

    for rec in records:
        candidates = city_cache.get((rec.get("city", ""), rec.get("province", "")), [])
        if not candidates:
            continue
        rec_postal = (rec.get("postal_code") or "").replace(" ", "").upper()
        rec_num = extract_street_number(rec.get("address") or "")
        best = next((c for c in candidates if rec_postal and c["postal"] == rec_postal), None)
        if not best:
            best = next((c for c in candidates if rec_num and c["street_num"] == rec_num), None)
        if not best and len(candidates) == 1:
            best = candidates[0]
        if best:
            if best["phone"] and not rec.get("phone"):
                rec["phone"] = best["phone"]
            if best["hours"] and not rec.get("opening_hours"):
                rec["opening_hours"] = best["hours"]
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
        records = enrich_all_records(records, brand)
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
