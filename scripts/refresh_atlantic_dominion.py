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


def normalize_province(raw: str) -> str:
    val = (raw or "").strip().upper()
    mapping = {
        "NEW BRUNSWICK": "NB",
        "NOUVEAU-BRUNSWICK": "NB",
        "NOVA SCOTIA": "NS",
        "NOUVELLE-ÉCOSSE": "NS",
        "PRINCE EDWARD ISLAND": "PE",
        "ÎLE-DU-PRINCE-ÉDOUARD": "PE",
        "NEWFOUNDLAND AND LABRADOR": "NL",
        "TERRE-NEUVE-ET-LABRADOR": "NL",
    }
    return mapping.get(val, val)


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


def lookup_city_listings(
    session: requests.Session, brand_query: str, city: str, province: str
) -> list[dict]:
    q_term = urllib.parse.quote(brand_query)
    loc_term = urllib.parse.quote(f"{city} {province}")
    url = f"{YP_SEARCH_BASE}/{q_term}/{loc_term}"

    try:
        resp = session.get(url, timeout=20)
        if not resp.ok:
            return []
    except Exception:
        return []

    listings = []

    ld_blocks = re.findall(
        r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>',
        resp.text,
        flags=re.S | re.I,
    )
    for block in ld_blocks:
        try:
            data = json.loads(block.strip())
        except Exception:
            continue

        candidates = []
        if isinstance(data, list):
            candidates.extend(data)
        elif isinstance(data, dict):
            candidates.append(data)
            if isinstance(data.get("itemListElement"), list):
                for el in data["itemListElement"]:
                    if isinstance(el, dict) and isinstance(el.get("item"), dict):
                        candidates.append(el["item"])

        for item in candidates:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or "")
            if "superstore" not in name.lower() and "dominion" not in name.lower():
                continue
            addr = item.get("address") or {}
            street = str(addr.get("streetAddress") or "")
            postal = str(addr.get("postalCode") or "").replace(" ", "").upper()
            phone = format_phone(str(item.get("telephone") or ""))
            hours = parse_yp_hours(item.get("openingHours"))
            if phone or hours:
                listings.append(
                    {
                        "street_num": extract_street_number(street),
                        "postal": postal,
                        "phone": phone,
                        "hours": hours,
                    }
                )

    card_blocks = re.findall(
        r'class="listing__content__wrapper"(.*?)</div>\s*</div>\s*</div>',
        resp.text,
        flags=re.S | re.I,
    )
    for card in card_blocks:
        clean_card = html.unescape(re.sub(r"<[^>]+>", " ", card))
        clean_card = re.sub(r"\s+", " ", clean_card)
        if "superstore" not in clean_card.lower() and "dominion" not in clean_card.lower():
            continue
        p_match = re.search(r"(\d{3}[\-\.\s]\d{3}[\-\.\s]\d{4})", clean_card)
        pc_match = re.search(r"\b([A-Z]\d[A-Z]\s*\d[A-Z]\d)\b", clean_card, re.I)
        num_match = re.search(r"\b(\d{1,5})\s+[A-Za-z]", clean_card)
        if p_match:
            listings.append(
                {
                    "street_num": num_match.group(1) if num_match else "",
                    "postal": pc_match.group(1).replace(" ", "").upper() if pc_match else "",
                    "phone": format_phone(p_match.group(1)),
                    "hours": "",
                }
            )

    return listings


def enrich_all_records(records: list, brand: dict) -> list:
    for rec in records:
        rec.setdefault("opening_hours", "")

    city_keys = sorted(
        {(r["city"], r["province"]) for r in records if r.get("city") and r.get("province")}
    )
    city_cache: dict[tuple[str, str], list[dict]] = {}

    with requests.Session() as session:
        session.headers.update(HEADERS)
        with ThreadPoolExecutor(max_workers=6) as pool:
            future_map = {
                pool.submit(
                    lookup_city_listings, session, brand["yp_query"], city, prov
                ): (city, prov)
                for city, prov in city_keys
            }
            for fut in as_completed(future_map):
                key = future_map[fut]
                city_cache[key] = fut.result()

    for rec in records:
        key = (rec.get("city", ""), rec.get("province", ""))
        candidates = city_cache.get(key, [])
        if not candidates:
            continue

        rec_postal = (rec.get("postal_code") or "").replace(" ", "").upper()
        rec_num = extract_street_number(rec.get("address") or "")

        best = None
        for cand in candidates:
            if rec_postal and cand["postal"] and rec_postal == cand["postal"]:
                best = cand
                break
            if rec_num and cand["street_num"] and rec_num == cand["street_num"]:
                best = cand
                break
        if not best and len(candidates) == 1:
            best = candidates[0]

        if best:
            if best["phone"] and not rec.get("phone"):
                rec["phone"] = best["phone"]
            if best["hours"] and not rec.get("opening_hours"):
                rec["opening_hours"] = best["hours"]

    return records


def fetch_from_alltheplaces_stats(brand: dict) -> list:
    resp = requests.get(ATP_LATEST_URL, headers=HEADERS, timeout=30)
    resp.raise_for_status()
    latest = resp.json()

    output_url = latest.get("output_url", "")
    run_base = output_url.rsplit("/", 1)[0]
    stats_url = latest.get("stats_url") or f"{run_base}/stats.json"

    spider_names = []
    s_resp = requests.get(stats_url, headers=HEADERS, timeout=30)
    if s_resp.ok:
        stats_data = s_resp.json()
        results = stats_data.get("results") if isinstance(stats_data, dict) else stats_data
        if isinstance(results, list):
            for entry in results:
                name = entry.get("spider") or entry.get("name") or ""
                if any(
                    k in name.lower()
                    for k in ("loblaw", "superstore", "dominion", "newfoundland", "atlantic")
                ):
                    spider_names.append(name)

    records = []
    seen = set()

    for spider in dict.fromkeys(spider_names):
        url = f"{run_base}/output/{spider}.geojson"
        try:
            g_resp = requests.get(url, headers=HEADERS, timeout=60)
            if not g_resp.ok:
                continue
            geojson = g_resp.json()
        except Exception as exc:
            print(f"ATP spider '{spider}' failed: {exc}")
            continue

        for feat in geojson.get("features", []):
            props = feat.get("properties") or {}
            geom = feat.get("geometry") or {}
            coords = geom.get("coordinates") or []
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

            records.append(
                {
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
