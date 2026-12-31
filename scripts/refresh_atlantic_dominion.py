from concurrent.futures import ThreadPoolExecutor, as_completed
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
        "base_url": "https://" + "www.atlanticsuperstore.ca/en/store-locator/details",
        "id_ranges": [range(300, 450), range(800, 1000)],
        "provinces": {"NB", "NS", "PE"},
        "keywords": ("atlantic superstore", "superstore"),
    },
    {
        "slug": "dominion",
        "brand_name": "Dominion",
        "base_url": "https://" + "www.newfoundlandgrocerystores.ca/en/store-locator/details",
        "id_ranges": [range(850, 1000)],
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


def extract_phone_and_hours_from_html(raw_html: str) -> tuple[str, str]:
    # Strip tags into normalized plain text so we can match rendered sections cleanly
    text = re.sub(r"<script[^>]*>.*?</script>", " ", raw_html, flags=re.S | re.I)
    text = re.sub(r"<style[^>]*>.*?</style>", " ", text, flags=re.S | re.I)
    text = html.unescape(re.sub(r"<[^>]+>", " ", text))
    text = re.sub(r"\s+", " ", text).strip()

    # 1. Extract Store Telephone (e.g., "Store Telephone 9028881581" or "Store & PC Express phone 9028881581")
    phone = ""
    phone_match = re.search(
        r"(?:Store\s+Telephone|Store\s*(?:&|and)\s*PC\s*Express\s*phone)\s*[:\-]?\s*(\+?1?[\s\-\.\(\)]*\d{3}[\s\-\.\)]*\d{3}[\s\-\.]*\d{4})",
        text,
        flags=re.I,
    )
    if phone_match:
        phone = format_phone(phone_match.group(1))

    # 2. Extract Weekly Store Hours block
    hours = ""
    store_hours_block = re.search(
        r"Store\s+Hours.*?Weekly\s+Hours\s*(.*?)(?:Pharmacy\s+Hours|Optical\s+Hours|Medical\s+clinic|Specsavers|View\s+Store\s+Flyer|Store\s+Telephone)",
        text,
        flags=re.I,
    )
    if store_hours_block:
        days_matches = re.findall(
            r"(Sunday|Monday|Tuesday|Wednesday|Thursday|Friday|Saturday)\s*:\s*([0-9]{1,2}:[0-9]{2}\s*[AP]M\s*-\s*[0-9]{1,2}:[0-9]{2}\s*[AP]M|CLOSED(?:\s*-\s*CLOSED)?)",
            store_hours_block.group(1),
            flags=re.I,
        )
        if days_matches:
            formatted_days = []
            for day, span in days_matches:
                clean_span = "Closed" if "CLOSED" in span.upper() else re.sub(r"\s+", " ", span).strip()
                formatted_days.append(f"{day[:3]}: {clean_span}")
            hours = "; ".join(formatted_days)

    # Fallback to meta description summary if Weekly Hours block wasn't matched
    if not hours:
        meta_hours = re.search(r"Hours:\s*Store\s*\(([^)]+)\)", text, flags=re.I)
        if meta_hours:
            hours = meta_hours.group(1).strip()

    return phone, hours


def enrich_store_details(session: requests.Session, record: dict) -> dict:
    url = record.get("website", "").strip()
    if not url:
        return record

    # Try both /en/store-locator/details/{id} and /store-locator/details/{id}
    candidate_urls = [url]
    if "/en/store-locator/" in url:
        candidate_urls.append(url.replace("/en/store-locator/", "/store-locator/"))

    for target_url in candidate_urls:
        try:
            resp = session.get(target_url, timeout=15)
            if resp.status_code != 200 or "404 |" in resp.text:
                continue
            phone, hours = extract_phone_and_hours_from_html(resp.text)
            if phone:
                record["phone"] = phone
            if hours:
                record["opening_hours"] = hours
            if phone or hours:
                break
        except Exception:
            continue

    return record


def enrich_all_records(records: list) -> list:
    for rec in records:
        rec.setdefault("opening_hours", "")

    with requests.Session() as session:
        session.headers.update(HEADERS)
        with ThreadPoolExecutor(max_workers=10) as pool:
            futures = [pool.submit(enrich_store_details, session, rec) for rec in records]
            for fut in as_completed(futures):
                fut.result()

    return records


def fetch_from_alltheplaces_stats(brand: dict) -> list:
    resp = requests.get(ATP_LATEST_URL, headers=HEADERS, timeout=30)
    resp.raise_for_status()
    latest = resp.json()

    output_url = latest.get("output_url", "")
    run_base = output_url.rsplit("/", 1)[0]
    stats_url = latest.get("stats_url") or f"{run_base}/stats.json"

    spider_names = []
    try:
        s_resp = requests.get(stats_url, headers=HEADERS, timeout=30)
        if s_resp.ok:
            stats_data = s_resp.json()
            results = stats_data.get("results") if isinstance(stats_data, dict) else stats_data
            if isinstance(results, list):
                for entry in results:
                    name = entry.get("spider") or entry.get("name") or ""
                    if any(k in name.lower() for k in ("loblaw", "superstore", "dominion", "newfoundland", "atlantic")):
                        spider_names.append(name)
    except Exception as exc:
        print(f"Could not read ATP stats.json: {exc}")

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
                    "source": "AllThePlaces",
                }
            )

    return records


def main() -> None:
    for out_dir in OUTPUT_DIRS:
        os.makedirs(out_dir, exist_ok=True)

    for brand in BRANDS:
        print(f"Fetching {brand['brand_name']} from AllThePlaces stats...")
        records = fetch_from_alltheplaces_stats(brand)

        if not records:
            raise RuntimeError(f"0 records fetched for {brand['brand_name']}; aborting.")

        print(f"Enriching phone and hours from official store pages for {len(records)} {brand['brand_name']} stores...")
        records = enrich_all_records(records)

        enriched_phones = sum(1 for r in records if r.get("phone"))
        enriched_hours = sum(1 for r in records if r.get("opening_hours"))
        print(f"Enriched {enriched_phones}/{len(records)} phones and {enriched_hours}/{len(records)} hours for {brand['brand_name']}")

        records.sort(key=lambda r: (r["province"], r["city"], r["address"]))
        filename = f"{brand['slug']}-businesses.json"

        for out_dir in OUTPUT_DIRS:
            out_path = os.path.join(out_dir, filename)
            with open(out_path, "w", encoding="utf-8") as f:
                json.dump(records, f, indent=2, ensure_ascii=False)
            print(f"Wrote {len(records)} records to {out_path}")

        time.sleep(1)


if __name__ == "__main__":
    main()
