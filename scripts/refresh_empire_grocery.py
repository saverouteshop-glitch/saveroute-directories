from concurrent.futures import ThreadPoolExecutor, as_completed
import html
import json
import os
import re
import time
import requests

OUTPUT_DIRS = ["data", "data/grocery"]
JINA_PREFIX = "https://" + "r.jina.ai/"

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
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


def fetch_text(session: requests.Session, url: str) -> str:
    attempts = [
        (url, {}),
        (f"{JINA_PREFIX}{url}", {"X-Return-Format": "html"}),
        (f"{JINA_PREFIX}{url}", {}),
    ]
    for target, extra_headers in attempts:
        try:
            resp = session.get(target, headers=extra_headers, timeout=25)
            if resp.ok and len(resp.text) > 300:
                return resp.text
        except Exception:
            continue
    return ""


def discover_urls(session: requests.Session, domain: str) -> list[str]:
    queue = [
        f"{domain}/robots.txt",
        f"{domain}/sitemap.xml",
        f"{domain}/sitemap_index.xml",
        f"{domain}/server-sitemap.xml",
        f"{domain}/sitemap/stores/sitemap/1.xml",
    ]
    visited = set()
    found_urls = []

    while queue:
        sm = queue.pop(0)
        if sm in visited:
            continue
        visited.add(sm)

        body = fetch_text(session, sm)
        if not body:
            continue

        nested_xml = re.findall(r"https?://[^\s<\"')]+\.xml(?:\?[^\s<\"')]*)?", body)
        for nx in nested_xml:
            if nx not in visited and ("store" in nx.lower() or "sitemap" in nx.lower()):
                queue.append(nx)

        matches = re.findall(r"https?://[^\s<\"')]+/stores/[^\s<\"')]+", body)
        for m in matches:
            clean_u = m.rstrip("/")
            if not clean_u.endswith("/stores"):
                found_urls.append(clean_u)

    return list(dict.fromkeys(found_urls))


def parse_store(session: requests.Session, brand: dict, url: str) -> dict | None:
    text = fetch_text(session, url)
    if not text:
        return None

    clean = re.sub(r"<[^>]+>", " ", html.unescape(text))
    clean = re.sub(r"\s+", " ", clean).strip()

    addr_match = re.search(
        r"(?:Address\s+|#\s*\d+\s+)(.*?)\s+([A-Za-zÀ-ÿ\.\-\'\s]+?)\s+(AB|BC|MB|NB|NL|NS|NT|NU|ON|PE|QC|SK|YT)\s+([A-Z]\d[A-Z]\s*\d[A-Z]\d)\b",
        clean,
    )
    if not addr_match:
        return None

    street = addr_match.group(1).strip()
    city = addr_match.group(2).strip()
    province = addr_match.group(3).strip().upper()
    postal = format_postal(addr_match.group(4))

    if province not in PROVINCE_CODES:
        return None

    slug_id = url.rstrip("/").split("/")[-1]
    title_m = re.search(r"<h1[^>]*>(.*?)</h1>", text, flags=re.S | re.I)
    if title_m:
        name = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", title_m.group(1)))).strip()
    else:
        md_title = re.search(r"(?:Title:\s*|#\s+)([^\n|]+)", text)
        name = md_title.group(1).strip() if md_title else f"{brand['brand_name']} {city}"

    if any(ex in name.lower() for ex in brand["exclude_keywords"]):
        return None

    p_match = re.search(r"(\+?1?[\s\-\.\(\)]*\d{3}[\s\-\.\)]*\d{3}[\s\-\.]*\d{4})", clean)
    phone = format_phone(p_match.group(1)) if p_match else ""

    day_pairs = re.findall(
        r"(Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday):\s*([0-9]{1,2}:[0-9]{2}\s*[ap]\.?m\.?\s*(?:to|-|–)\s*[0-9]{1,2}:[0-9]{2}\s*[ap]\.?m\.?|Closed)",
        clean,
        flags=re.I,
    )
    hours = ""
    if day_pairs:
        seen_d = {}
        for d, h in day_pairs:
            key = d[:3].capitalize()
            if key not in seen_d:
                seen_d[key] = re.sub(r"\s+", " ", h).strip()
        hours = "; ".join(f"{k}: {v}" for k, v in seen_d.items())

    lat_m = re.search(r'"latitude"\s*:\s*([0-9\.\-]+)', text)
    lng_m = re.search(r'"longitude"\s*:\s*([0-9\.\-]+)', text)

    return {
        "id": f"{brand['slug']}-{slug_id}",
        "store_number": slug_id,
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
        "lat": round(float(lat_m.group(1)), 6) if lat_m else 0.0,
        "lng": round(float(lng_m.group(1)), 6) if lng_m else 0.0,
        "source": f"{brand['brand_name']} Store Locator",
    }


def main() -> None:
    for out_dir in OUTPUT_DIRS:
        os.makedirs(out_dir, exist_ok=True)

    with requests.Session() as session:
        session.headers.update(HEADERS)

        for brand in BRANDS:
            urls = discover_urls(session, brand["domain"])
            print(f"{brand['brand_name']}: discovered {len(urls)} store URLs")
            if not urls:
                raise RuntimeError(f"0 store URLs discovered for {brand['brand_name']}; aborting.")

            records = []
            with ThreadPoolExecutor(max_workers=6) as pool:
                futures = [pool.submit(parse_store, session, brand, u) for u in urls]
                for fut in as_completed(futures):
                    rec = fut.result()
                    if rec:
                        records.append(rec)

            if not records:
                raise RuntimeError(f"0 records parsed for {brand['brand_name']}; aborting.")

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
