import json
import os
import re
import time
import xml.etree.ElementTree as ET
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
        "domain": "https://atlanticsuperstore.ca",
        "provinces": {"NB", "NS", "PE"},
        "keywords": ("atlantic superstore", "superstore"),
    },
    {
        "slug": "dominion",
        "brand_name": "Dominion",
        "domain": "https://newfoundlandgrocerystores.ca",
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


def fetch_from_alltheplaces_manifest(brand: dict) -> list:
    resp = requests.get(ATP_LATEST_URL, headers=HEADERS, timeout=30)
    resp.raise_for_status()
    latest = resp.json()

    output_url = latest.get("output_url", "")
    base_url = output_url.rsplit("/", 1)[0]

    # Discover actual spider GeoJSON URLs from the run summary/spiders list if present
    spider_urls = []
    spiders = latest.get("spiders") or []
    if isinstance(spiders, list):
        for s in spiders:
            name = s if isinstance(s, str) else (s.get("name") or s.get("spider") or "")
            if any(k in name.lower() for k in ("loblaw", "superstore", "dominion", "newfoundland", "atlantic")):
                spider_urls.append(f"{base_url}/output/{name}.geojson")

    # Also check the run's output index page for matching .geojson links
    if not spider_urls:
        try:
            idx_resp = requests.get(f"{base_url}/output/", headers=HEADERS, timeout=30)
            if idx_resp.ok:
                found = re.findall(r'href="([^"]*?(?:loblaw|superstore|dominion|newfoundland|atlantic)[^"]*?\.geojson)"', idx_resp.text, re.I)
                for fn in dict.fromkeys(found):
                    spider_urls.append(fn if fn.startswith("http") else f"{base_url}/output/{fn.lstrip('./')}")
        except Exception as exc:
            print(f"Could not list ATP output index: {exc}")

    records = []
    seen = set()

    for url in spider_urls:
        try:
            g_resp = requests.get(url, headers=HEADERS, timeout=60)
            if not g_resp.ok:
                continue
            geojson = g_resp.json()
        except Exception as exc:
            print(f"ATP fetch failed for {url}: {exc}")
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


def extract_store_urls_from_sitemap(sitemap_url: str, seen_sitemaps: set) -> list:
    if sitemap_url in seen_sitemaps:
        return []
    seen_sitemaps.add(sitemap_url)

    resp = requests.get(sitemap_url, headers=HEADERS, timeout=30)
    resp.raise_for_status()
    root = ET.fromstring(resp.content)

    store_urls = []
    for loc in root.findall(".//{*}loc"):
        url = (loc.text or "").strip()
        if not url:
            continue
        if url.endswith(".xml") and ("store" in url.lower() or "sitemap" in url.lower()):
            store_urls.extend(extract_store_urls_from_sitemap(url, seen_sitemaps))
        elif "/en/store-locator/details/" in url or "/store-locator/details/" in url:
            store_urls.append(url)

    return list(dict.fromkeys(store_urls))


def fetch_from_official_sitemap(brand: dict) -> list:
    sitemap_index = f"{brand['domain']}/sitemap.xml"
    detail_urls = extract_store_urls_from_sitemap(sitemap_index, set())
    print(f"Found {len(detail_urls)} store detail URLs in {sitemap_index}")

    records = []
    seen = set()

    for url in detail_urls:
        store_num = url.rstrip("/").split("/")[-1]
        if store_num in seen:
            continue
        seen.add(store_num)

        try:
            page = requests.get(url, headers=HEADERS, timeout=30)
            if not page.ok:
                continue
        except Exception:
            continue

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
            continue

        addr = parsed_store.get("address") or {}
        geo = parsed_store.get("geo") or {}
        prov = normalize_province(addr.get("addressRegion") or "")
        if prov and prov not in brand["provinces"]:
            continue

        lat = geo.get("latitude")
        lng = geo.get("longitude")
        if lat is None or lng is None:
            continue

        records.append(
            {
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
        )
        time.sleep(0.25)

    return records


def main() -> None:
    for out_dir in OUTPUT_DIRS:
        os.makedirs(out_dir, exist_ok=True)

    for brand in BRANDS:
        print(f"Fetching {brand['brand_name']} from AllThePlaces manifest...")
        records = fetch_from_alltheplaces_manifest(brand)

        if not records:
            print(f"Falling back to official sitemap & JSON-LD pages for {brand['brand_name']}...")
            records = fetch_from_official_sitemap(brand)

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
