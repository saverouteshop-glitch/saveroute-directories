import json
import os
import time
import urllib.parse
import urllib.request

OVERPASS_ENDPOINTS = [
    "https://overpass-api.de",
    "https://kumi.systems",
    "https://overpass-api.de",
]

OUTPUT_DIRS = ["data", "data/grocery"]

BRANDS = [
    {
        "slug": "atlantic-superstore",
        "brand_name": "Atlantic Superstore",
        "wikidata": "Q4816566",
        "regex": "Atlantic Superstore",
        "provinces": ["NB", "NS", "PE"],
    },
    {
        "slug": "dominion",
        "brand_name": "Dominion",
        "wikidata": "Q5291079",
        "regex": "^Dominion$",
        "provinces": ["NL"],
    },
]


def fetch_overpass(query: str) -> dict:
    data = urllib.parse.urlencode({"data": query}).encode("utf-8")
    headers = {"User-Agent": "SaveRouteDirectories/1.0"}
    last_err = None

    for endpoint in OVERPASS_ENDPOINTS:
        try:
            req = urllib.request.Request(endpoint, data=data, headers=headers, method="POST")
            with urllib.request.urlopen(req, timeout=90) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except Exception as exc:
            last_err = exc
            time.sleep(2)

    raise RuntimeError(f"All Overpass endpoints failed: {last_err}")


def build_query(brand: dict) -> str:
    prov_filters = "".join(
        f'area["ISO3166-2"="CA-{p}"]->.a_{p};' for p in brand["provinces"]
    )
    union_parts = []
    for p in brand["provinces"]:
        union_parts.append(
            f'nwr(area.a_{p})["shop"~"supermarket|grocery"]["brand:wikidata"="{brand["wikidata"]}"];'
        )
        union_parts.append(
            f'nwr(area.a_{p})["shop"~"supermarket|grocery"]["name"~"{brand["regex"]}",i];'
        )
    union_block = "\n  ".join(union_parts)

    return f"""
[out:json][timeout:60];
{prov_filters}
(
  {union_block}
);
out center tags;
""".strip()


def format_records(elements: list, default_brand: str) -> list:
    seen = set()
    records = []

    for el in elements:
        osm_key = f"{el.get('type')}/{el.get('id')}"
        if osm_key in seen:
            continue
        seen.add(osm_key)

        tags = el.get("tags", {})
        lat = el.get("lat") or el.get("center", {}).get("lat")
        lon = el.get("lon") or el.get("center", {}).get("lon")
        if lat is None or lon is None:
            continue

        housenumber = tags.get("addr:housenumber", "").strip()
        street = tags.get("addr:street", "").strip()
        address = " ".join(part for part in [housenumber, street] if part)

        city = tags.get("addr:city", "").strip()
        province = tags.get("addr:province") or tags.get("addr:state") or ""
        postal_code = tags.get("addr:postcode", "").strip()

        record = {
            "id": osm_key,
            "name": tags.get("name", default_brand).strip(),
            "brand": default_brand,
            "category": "Grocery",
            "address": address,
            "city": city,
            "province": province.strip(),
            "postal_code": postal_code,
            "phone": (tags.get("phone") or tags.get("contact:phone") or "").strip(),
            "website": (tags.get("website") or tags.get("contact:website") or "").strip(),
            "hours": tags.get("opening_hours", "").strip(),
            "lat": round(float(lat), 6),
            "lng": round(float(lon), 6),
            "source": "OpenStreetMap",
        }
        records.append(record)

    records.sort(key=lambda r: (r["province"], r["city"], r["address"]))
    return records


def main() -> None:
    for out_dir in OUTPUT_DIRS:
        os.makedirs(out_dir, exist_ok=True)

    for brand in BRANDS:
        query = build_query(brand)
        raw = fetch_overpass(query)
        records = format_records(raw.get("elements", []), brand["brand_name"])

        if not records:
            raise RuntimeError(f"0 records returned for {brand['brand_name']}; aborting overwrite.")

        filename = f"{brand['slug']}-businesses.json"
        for out_dir in OUTPUT_DIRS:
            out_path = os.path.join(out_dir, filename)
            with open(out_path, "w", encoding="utf-8") as f:
                json.dump(records, f, indent=2, ensure_ascii=False)
            print(f"Wrote {len(records)} records to {out_path}")

        time.sleep(2)


if __name__ == "__main__":
    main()
