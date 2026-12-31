from concurrent.futures import ThreadPoolExecutor, as_completed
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
                    "phone": (props.get("phone") or "").strip(),
                    "website": (props.get("website") or "").strip(),
                    "lat": round(float(coords[1]), 6),
                    "lng": round(float(coords[0]), 6),
                    "source": "AllThePlaces",
                }
            )

    return records


def fetch_single_store_page(session: requests.Session, brand: dict, store_num: str) -> dict | None:
    url = f"{brand['base_url']}/{store_num}"
    try:
        page = session.get(url, timeout=15)
        if page.status_code != 200:
            return None
    except Exception:
        return None

    ld_blocks = re.findall(
        r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>',
        page.text,
        flags=re.S | re.I,
    )

    parsed_store = None
    for raw_ld in ld_blocks:
        try:
            obj = json.loads(raw_ld.strip())
        except Exception:
            continue
        items = obj if isinstance(obj, list) else [obj]
        for item in items:
            if isinstance(item, dict) and item.get("@type") in ("GroceryStore", "Store", "LocalBusiness"):
                parsed_store = item
                break
        if parsed_store:
            break

    if not parsed_store:
        return None

    addr = parsed_store.get("address") or {}
    geo = parsed_store.get("geo") or {}
    prov = normalize_province(addr.get("addressRegion") or "")
    if prov and prov not in brand["provinces"]:
        return None

    lat = geo.get("latitude")
    lng = geo.get("longitude")
    if lat is None or lng is None:
        return None

    return {
        "id": f"loblaw-{store_num}",
        "store_number": store_num,
        "name": (parsed_store.get("name") or brand["brand_name"]).strip(),
        "brand": brand["brand_name"],
        "category": "Grocery",
        "address": (addr.get("streetAddress") or "").strip(),
        "city": (addr.get("addressLocality") or "").strip(),
        "province": prov,
        "postal_code": (addr.get("postalCode") or "").strip(),
        "phone": (parsed_store.get("telephone") or "").strip(),
        "website": url,
        "lat": round(float(lat), 6),
        "lng": round(float(lng), 6),
        "source": "Loblaw Store Locator",
    }


def fetch_from_official_store_pages(brand: dict) -> list:
    candidate_ids = [f"{num:04d}" for rng in brand["id_ranges"] for num in rng]
    records = []

    with requests.Session() as session:
        session.headers.update(HEADERS)
        with ThreadPoolExecutor(max_workers=20) as pool:
            futures = {
                pool.submit(fetch_single_store_page, session, brand, sid): sid
                for sid in candidate_ids
            }
            for fut in as_completed(futures):
                rec = fut.result()
                if rec:
                    records.append(rec)

    return records


def main() -> None:
    for out_dir in OUTPUT_DIRS:
        os.makedirs(out_dir, exist_ok=True)

    for brand in BRANDS:
        print(f"Fetching {brand['brand_name']} from AllThePlaces stats...")
        records = fetch_from_alltheplaces_stats(brand)

        if not records:
            print(f"Scanning official {brand['brand_name']} store pages...")
            records = fetch_from_official_store_pages(brand)

        if not records:
            raise RuntimeError(f"0 records fetched for {brand['brand_name']}; aborting.")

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
