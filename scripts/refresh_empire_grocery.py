from concurrent.futures import ThreadPoolExecutor, as_completed
import html
import json
import os
import re
import time
import requests

OUTPUT_DIRS = ["data", "data/grocery"]
ATP_LATEST_URL = "https://" + "alltheplaces-data.openaddresses.io/runs/latest.json"
JINA_PREFIX = "https://" + "r.jina.ai/"

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,application/json;q=0.8,*/*;q=0.7",
    "Accept-Language": "en-CA,en;q=0.9",
}

BRANDS = [
    {
        "slug": "sobeys",
        "brand_name": "Sobeys",
        "domain": "https://" + "https://sobeys.com",
        "storelocators_urls": [
            "https://" + "https://storelocators.com",
            "https://" + "https://storelocators.com",
            "https://" + "https://storelocators.com",
            "https://" + "https://storelocators.com",
            "https://" + "https://storelocators.com",
            "https://" + "https://storelocators.com",
            "https://" + "https://storelocators.com",
            "https://" + "https://storelocators.com",
            "https://" + "https://storelocators.com",
            "https://" + "https://storelocators.com",
        ],
        "exclude_keywords": ("sobeys liquor", "sobeys pharmacy", "sobeys express"),
    },
    {
        "slug": "foodland",
        "brand_name": "Foodland",
        "domain": "https://" + "www.foodland.ca",
        "storelocators_urls": [
            "https://" + "https://storelocators.com",
            "https://" + "https://storelocators.com",
            "https://" + "https://storelocators.com",
            "https://" + "https://storelocators.com",
            "https://" + "https://storelocators.com",
            "https://" + "https://storelocators.com",
        ],
        "exclude_keywords": ("foodland liquor",),
    },
]

PROVINCE_MAP = {
    "ALBERTA": "AB",
    "BRITISH COLUMBIA": "BC",
    "COLOMBIE-BRITANNIQUE": "BC",
    "MANITOBA": "MB",
    "NEW BRUNSWICK": "NB",
    "NOUVEAU-BRUNSWICK": "NB",
    "NEWFOUNDLAND AND LABRADOR": "NL",
    "TERRE-NEUVE-ET-LABRADOR": "NL",
    "NOVA SCOTIA": "NS",
    "NOUVELLE-ÉCOSSE": "NS",
    "NORTHWEST TERRITORIES": "NT",
    "NUNAVUT": "NU",
    "ONTARIO": "ON",
    "PRINCE EDWARD ISLAND": "PE",
    "ÎLE-DU-PRINCE-ÉDOUARD": "PE",
    "QUEBEC": "QC",
    "QUÉBEC": "QC",
    "SASKATCHEWAN": "SK",
    "YUKON": "YT",
}

PROVINCE_CODES = set(PROVINCE_MAP.values())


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


def format_postal(raw_postal: str) -> str:
    clean = re.sub(r"[^A-Za-z0-9]", "", raw_postal or "").upper()
    if len(clean) == 6:
        return f"{clean[:3]} {clean[3:]}"
    return (raw_postal or "").strip().upper()


def format_hours(raw_hours: str) -> str:
    clean = re.sub(r"\s+", " ", (raw_hours or "")).strip()
    if not clean:
        return ""
    clean = re.sub(r"\s*SatClosed\b", "", clean, flags=re.I)
    clean = re.sub(r"(?<=[0-9APMapm])\s+(?=(?:Sun|Mon|Tue|Wed|Thu|Fri|Sat))", "; ", clean)
    clean = re.sub(r"\b(Sun|Mon|Tue|Wed|Thu|Fri|Sat)(?:–|-)(Sun|Mon|Tue|Wed|Thu|Fri|Sat)(?=\d)", r"\1–\2 ", clean)
    clean = re.sub(r"\b(Sun|Mon|Tue|Wed|Thu|Fri|Sat)(?=\d)", r"\1 ", clean)
    return clean.strip(" ;")


def fetch_from_storelocators(session: requests.Session, brand: dict) -> list[dict]:
    records = []
    seen_postals = set()

    for url in brand["storelocators_urls"]:
        try:
            resp = session.get(url, timeout=25)
            if not resp.ok:
                continue
        except Exception:
            continue

        for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", resp.text, flags=re.S | re.I):
            cells = [
                re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", td))).strip()
                for td in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", tr, flags=re.S | re.I)
            ]
            if len(cells) < 7:
                continue

            postal = format_postal(cells[4])
            compact_pc = postal.replace(" ", "")
            if not re.match(r"^[A-Z]\d[A-Z]\d[A-Z]\d$", compact_pc):
                continue

            prov = normalize_province(cells[3])
            if prov not in PROVINCE_CODES:
                continue

            name = cells[0].strip() or brand["brand_name"]
            if any(ex in name.lower() for ex in brand["exclude_keywords"]):
                continue

            dedup_key = f"{compact_pc}-{cells[1].strip().lower()}"
            if dedup_key in seen_postals:
                continue
            seen_postals.add(dedup_key)

            lat_m = re.search(r'data-lat=["\']([0-9\.\-]+)["\']', tr)
            lng_m = re.search(r'data-lng=["\']([0-9\.\-]+)["\']', tr)

            records.append({
                "id": f"{brand['slug']}-{compact_pc.lower()}-{len(records) + 1}",
                "store_number": "",
                "name": name,
                "brand": brand["brand_name"],
                "category": "Grocery",
                "address": cells[1].strip(),
                "city": cells[2].strip(),
                "province": prov,
                "postal_code": postal,
                "phone": format_phone(cells[6]),
                "opening_hours": format_hours(cells[7] if len(cells) > 7 else ""),
                "website": f"{brand['domain']}/stores",
                "lat": round(float(lat_m.group(1)), 6) if lat_m else 0.0,
                "lng": round(float(lng_m.group(1)), 6) if lng_m else 0.0,
                "source": "StoreLocators",
            })

    return records


def discover_urls_via_proxy(session: requests.Session, domain: str) -> list[str]:
    sitemaps = [
        f"{domain}/sitemap.xml",
        f"{domain}/sitemap/stores/sitemap/1.xml",
        f"{domain}/store-sitemap.xml",
    ]
    store_urls = []
    for sm in sitemaps:
        for target in (sm, f"{JINA_PREFIX}{sm}"):
            try:
                resp = session.get(target, timeout=25)
                if not resp.ok:
                    continue
                found = re.findall(r"https?://[^\s<\"')]+/stores/[^\s<\"')]+", resp.text)
                if found:
                    store_urls.extend(u.rstrip("/") for u in found if not u.rstrip("/").endswith("/stores"))
                    break
            except Exception:
                continue
        if store_urls:
            break
    return list(dict.fromkeys(store_urls))


def parse_store_via_proxy(session: requests.Session, brand: dict, url: str) -> dict | None:
    text = ""
    for target in (url, f"{JINA_PREFIX}{url}"):
        try:
            resp = session.get(target, timeout=25)
            if resp.ok and len(resp.text) > 500:
                text = resp.text
                break
        except Exception:
            continue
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

    slug_id = url.rstrip("/").split("/")[-1]
    title_m = re.search(r"(?:Title:\s*|#\s+)([^\n|]+)", text)
    name = title_m.group(1).strip() if title_m else f"{brand['brand_name']} {city}"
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
            k = d[:3].capitalize()
            if k not in seen_d:
                seen_d[k] = re.sub(r"\s+", " ", h).strip()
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

