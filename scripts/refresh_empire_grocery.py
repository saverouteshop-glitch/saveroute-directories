from concurrent.futures import ThreadPoolExecutor, as_completed
import html
import json
import os
import re
import time
import xml.etree.ElementTree as ET
import requests

OUTPUT_DIRS = ["data", "data/grocery"]

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,application/json;q=0.8,*/*;q=0.7",
    "Accept-Language": "en-CA,en;q=0.9",
}

BRANDS = [
    {
        "slug": "sobeys",
        "brand_name": "Sobeys",
        "domain": "https://" + "www.sobeys.com",
        "exclude_keywords": ("sobeys liquor", "sobeys pharmacy", "sobeys express"),
    },
    {
        "slug": "foodland",
        "brand_name": "Foodland",
        "domain": "https://" + "www.foodland.ca",
        "exclude_keywords": ("foodland liquor",),
    },
]

PROVINCE_CODES = {"AB", "BC", "MB", "NB", "NL", "NS", "NT", "NU", "ON", "PE", "QC", "SK", "YT"}


def format_phone(raw_phone: str) -> str:
    digits = re.sub(r"\D", "", raw_phone or "")
    if len(digits) == 11 and digits.startswith("1"):
        digits = digits[1:]
    if len(digits) == 10:
        return f"{digits[:3]}-{digits[3:6]}-{digits[6:]}"
    return (raw_phone or "").strip()


def format_postal(raw_postal: str) -> str:
    clean = re.sub(r"[^A-Za-z0-9]", "", raw_postal or "").upper()
    if len(clean) == 6:
        return f"{clean[:3]} {clean[3:]}"
    return (raw_postal or "").strip().upper()


def discover_store_urls(session: requests.Session, domain: str) -> list[str]:
    candidates = [
        f"{domain}/sitemap.xml",
        f"{domain}/sitemap/stores/sitemap/1.xml",
    ]
    visited = set()
    store_urls = []

    while candidates:
        sm_url = candidates.pop(0)
        if sm_url in visited:
            continue
        visited.add(sm_url)

        try:
            resp = session.get(sm_url, timeout=30)
            if not resp.ok:
                continue
            root = ET.fromstring(resp.content)
        except Exception:
            continue

        for loc in root.findall(".//{*}loc"):
            url = (loc.text or "").strip()
            if not url:
                continue
            if url.endswith(".xml") and "store" in url.lower():
                if url not in visited:
                    candidates.append(url)
            elif "/stores/" in url and not url.rstrip("/").endswith("/stores"):
                store_urls.append(url)

    return list(dict.fromkeys(store_urls))


def parse_store_page(session: requests.Session, brand: dict, url: str) -> dict | None:
    try:
        resp = session.get(url, timeout=25)
        if not resp.ok:
            return None
    except Exception:
        return None

    raw_html = resp.text
    slug_id = url.rstrip("/").split("/")[-1]

    # 1. Try JSON-LD structured data first
    ld_store = None
    for block in re.findall(r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>', raw_html, flags=re.S | re.I):
        try:
            obj = json.loads(block.strip())
        except Exception:
            continue
        items = obj if isinstance(obj, list) else [obj]
        for item in items:
            if isinstance(item, dict) and item.get("@type") in ("GroceryStore", "Store", "LocalBusiness"):
                ld_store = item
                break
        if ld_store:
            break

    # 2. Extract plain text for fallback fields
    clean_text = re.sub(r"<script[^>]*>.*?</script>", " ", raw_html, flags=re.S | re.I)
    clean_text = re.sub(r"<style[^>]*>.*?</style>", " ", clean_text, flags=re.S | re.I)
    clean_text = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", clean_text))).strip()

    h1_match = re.search(r"<h1[^>]*>(.*?)</h1>", raw_html, flags=re.S | re.I)
    h1_name = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", h1_match.group(1)))).strip() if h1_match else ""

    name = (ld_store.get("name") if ld_store else "") or h1_name or brand["brand_name"]
    name = name.strip()
    if any(ex in name.lower() for ex in brand["exclude_keywords"]):
        return None

    addr_obj = (ld_store.get("address") or {}) if ld_store else {}
    street = str(addr_obj.get("streetAddress") or "").strip()
    city = str(addr_obj.get("addressLocality") or "").strip()
    province = str(addr_obj.get("addressRegion") or "").strip().upper()
    postal = format_postal(str(addr_obj.get("postalCode") or ""))

    if not (street and city and province in PROVINCE_CODES):
        addr_match = re.search(
            r"Address\s+(.*?)\s+([A-Za-zÀ-ÿ\.\-\'\s]+?)\s+(AB|BC|MB|NB|NL|NS|NT|NU|ON|PE|QC|SK|YT)\s+([A-Z]\d[A-Z]\s*\d[A-Z]\d)\b",
            clean_text,
        )
        if addr_match:
            street = street or addr_match.group(1).strip()
            city = city or addr_match.group(2).strip()
            province = province or addr_match.group(3).strip().upper()
            postal = postal or format_postal(addr_match.group(4))

    if province not in PROVINCE_CODES:
        return None

    # Phone
    phone = format_phone(str(ld_store.get("telephone") or "")) if ld_store else ""
    if not phone:
        p_match = re.search(r"Phone:\s*\+?1?[\s\-\.\(\)]*(\d{3}[\s\-\.\)]*\d{3}[\s\-\.]*\d{4})", clean_text, flags=re.I)
        if p_match:
            phone = format_phone(p_match.group(1))

    # Store Hours
    hours = ""
    hours_section = re.search(r"Store Hours\s+Holiday Hours\s+(.*?)(?:December|January|No holidays|Address\s+)", clean_text, flags=re.I)
    if hours_section:
        day_pairs = re.findall(
            r"(Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday):\s*([0-9]{1,2}:[0-9]{2}\s*[ap]\.?m\.?\s*to\s*[0-9]{1,2}:[0-9]{2}\s*[ap]\.?m\.?|Closed)",
            hours_section.group(1),
            flags=re.I,
        )
        if day_pairs:
            hours = "; ".join(f"{d[:3]}: {re.sub(r'\s+', ' ', h).strip()}" for d, h in day_pairs)

    if not hours and ld_store and isinstance(ld_store.get("openingHours"), list):
        hours = "; ".join(str(h).strip() for h in ld_store["openingHours"] if str(h).strip())

    # Coordinates
    lat = None
    lng = None
    if ld_store and isinstance(ld_store.get("geo"), dict):
        lat = ld_store["geo"].get("latitude")
        lng = ld_store["geo"].get("longitude")

    if lat is None or lng is None:
        lat_m = re.search(r'"latitude"\s*:\s*([0-9\.\-]+)', raw_html)
        lng_m = re.search(r'"longitude"\s*:\s*([0-9\.\-]+)', raw_html)
        if lat_m and lng_m:
            lat = float(lat_m.group(1))
            lng = float(lng_m.group(1))

    if lat is None or lng is None:
        return None

    store_num_m = re.search(r"#\s*(\d+)", raw_html)
    store_num = store_num_m.group(1) if store_num_m else slug_id

    return {
        "id": f"{brand['slug']}-{slug_id}",
        "store_number": store_num,
        "name": name,
        "brand": brand["brand_name"],
        "category": "Grocery",
        "address": street,
        "city": city,
        "province": province,
        "postal_code": postal,
        "phone": phone,
        "opening_hours": hours,
        "website": url,
        "lat": round(float(lat), 6),
        "lng": round(float(lng), 6),
        "source": f"{brand['brand_name']} Store Locator",
    }


def main() -> None:
    for out_dir in OUTPUT_DIRS:
        os.makedirs(out_dir, exist_ok=True)

    with requests.Session() as session:
        session.headers.update(HEADERS)

        for brand in BRANDS:
            urls = discover_store_urls(session, brand["domain"])
            print(f"{brand['brand_name']}: discovered {len(urls)} store URLs")
            if not urls:
                raise RuntimeError(f"0 store URLs found in sitemap for {brand['brand_name']}; aborting.")

            records = []
            with ThreadPoolExecutor(max_workers=12) as pool:
                futures = [pool.submit(parse_store_page, session, brand, u) for u in urls]
                for fut in as_completed(futures):
                    rec = fut.result()
                    if rec:
                        records.append(rec)

            if not records:
                raise RuntimeError(f"0 store records parsed for {brand['brand_name']}; aborting.")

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
