import json
import os
import time
import requests

OUTPUT_DIRS = ["data", "data/grocery"]

LOBLAW_API_URL = "https://" + "api.pcexpress.ca/pcx-bff/api/v1/pickup-locations"
ATP_LATEST_URL = "https://" + "alltheplaces-data.openaddresses.io/runs/latest.json"

BASE_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Accept": "application/json",
    "Origin": "https://atlanticsuperstore.ca",
    "Referer": "https://atlanticsuperstore.ca",
}

BRANDS = [
    {
        "slug": "atlantic-superstore",
        "brand_name": "Atlantic Superstore",
        "banner_ids": ["superstore", "atlanticsuperstore"],
        "provinces": {"NB", "NS", "PE"},
        "atp_spiders": ["atlantic_superstore_ca", "real_atlantic_superstore_ca"],
    },
    {
        "slug": "dominion",
        "brand_name": "Dominion",
        "banner_ids": ["dominion"],
        "provinces": {"NL"},
        "atp_spiders": ["dominion_stores_ca", "dominion_ca"],
    },
]


def fetch_from_loblaw(brand: dict) -> list:
    records = []
    seen = set()

    for banner in brand["banner_ids"]:
        headers = {**BASE_HEADERS, "Site-Banner": banner}
        try:
            resp = requests.get(
                LOBLAW_API_URL,
                params={"bannerIds": banner},
                headers=headers,
                timeout=45,
            )
            resp.raise_for_status()
            data = resp.json()
        except Exception as exc:
            print(f"Loblaw API request failed for banner '{banner}': {exc}")
            continue

        locations = data if isinstance(data, list) else data.get("locations", [])
        for loc in locations:
            addr = loc.get("address") or {}
            prov = (addr.get("region") or addr.get("province") or "").strip().upper()
            if prov not in brand["provinces"]:
                continue

            store_id = str(loc.get("storeId") or loc.get("id") or "")
            if not store_id or store_id in seen:
                continue
            seen.add(store_id)

            geo = loc.get("geoPoint") or {}
            lat = geo.get("latitude")
            lng = geo.get("longitude")
            if lat is None or lng is None:
                continue

            records.append(
                {
                    "id": f"loblaw-{store_id}",
                    "store_number": store_id,
                    "name": (loc.get("name") or brand["brand_name"]).strip(),
                    "brand": brand["brand_name"],
                    "category": "Grocery",
                    "address": (addr.get("line1") or addr.get("streetAddress") or "").strip(),
                    "city": (addr.get("town") or addr.get("city") or "").strip(),
                    "province": prov,
                    "postal_code": (addr.get("postalCode") or "").strip(),
                    "phone": (loc.get("phoneNumber") or "").strip(),
                    "website": (loc.get("url") or "").strip(),
                    "lat": round(float(lat), 6),
                    "lng": round(float(lng), 6),
                    "source": "Loblaw Store Locator",
                }
            )

    return records


def fetch_from_alltheplaces(brand: dict) -> list:
    resp = requests.get(ATP_LATEST_URL, timeout=30)
    resp.raise_for_status()
    latest = resp.json()

    output_url = latest.get("output_url", "")
    base_url = output_url.rsplit("/", 1)[0]

    records = []
    seen = set()

    for spider in brand["atp_spiders"]:
        url = f"{base_url}/output/{spider}.geojson"
        try:
            g_resp = requests.get(url, timeout=45)
            g_resp.raise_for_status()
            geojson = g_resp.json()
        except Exception as exc:
            print(f"AllThePlaces spider '{spider}' unavailable: {exc}")
            continue

        for feat in geojson.get("features", []):
            props = feat.get("properties") or {}
            geom = feat.get("geometry") or {}
            coords = geom.get("coordinates") or []
            if len(coords) < 2:
                continue

            ref = str(props.get("ref") or f"{coords[1]},{coords[0]}")
            if ref in seen:
                continue
            seen.add(ref)

            prov = (props.get("addr:state") or "").strip().upper()
            if prov and prov not in brand["provinces"]:
                continue

            records.append(
                {
                    "id": f"atp-{brand['slug']}-{ref}",
                    "store_number": str(props.get("ref") or ""),
                    "name": (props.get("name") or brand["brand_name"]).strip(),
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


def main() -> None:
    for out_dir in OUTPUT_DIRS:
        os.makedirs(out_dir, exist_ok=True)

    for brand in BRANDS:
        records = fetch_from_loblaw(brand)
        if not records:
            print(f"Falling back to AllThePlaces latest run for {brand['brand_name']}...")
            records = fetch_from_alltheplaces(brand)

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
