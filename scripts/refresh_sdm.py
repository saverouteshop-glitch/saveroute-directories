import concurrent.futures, json, pathlib, re, time, urllib.request, xml.etree.ElementTree as ET

SITEMAP_INDEX = "https://" + "www.shoppersdrugmart.ca/sitemap.xml"
OUT_PATH = "data/pharmacy/shoppers-pharmaprix-businesses.json"

PROV_MAP = {
    "quebec": "QC", "québec": "QC", "qc": "QC",
    "ontario": "ON", "on": "ON",
    "british columbia": "BC", "colombie-britannique": "BC", "bc": "BC",
    "alberta": "AB", "ab": "AB",
    "saskatchewan": "SK", "sk": "SK",
    "manitoba": "MB", "mb": "MB",
    "new brunswick": "NB", "nouveau-brunswick": "NB", "nb": "NB",
    "nova scotia": "NS", "nouvelle-écosse": "NS", "ns": "NS",
    "prince edward island": "PE", "île-du-prince-édouard": "PE", "pe": "PE",
    "newfoundland and labrador": "NL", "terre-neuve-et-labrador": "NL", "nl": "NL",
    "yukon": "YT", "yt": "YT",
    "northwest territories": "NT", "territoires du nord-ouest": "NT", "nt": "NT",
    "nunavut": "NU", "nu": "NU",
}

def fetch_text(url, timeout=25):
    req = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-CA,en;q=0.9,fr-CA;q=0.8",
    })
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "replace")

def fmt_phone(raw):
    d = re.sub(r"\D", "", str(raw or ""))
    if len(d) == 11 and d.startswith("1"):
        d = d[1:]
    return f"{d[:3]} {d[3:6]}-{d[6:]}" if len(d) == 10 else str(raw or "").strip()

def get_store_urls():
    xml_text = fetch_text(SITEMAP_INDEX)
    root = ET.fromstring(xml_text)
    locs = [el.text.strip() for el in root.findall(".//{*}loc") if el.text]
    store_urls = []
    sub_sitemaps = [u for u in locs if u.endswith(".xml")]
    if sub_sitemaps:
        for sm in sub_sitemaps:
            if "store" not in sm.lower() and len(sub_sitemaps) > 5:
                continue
            try:
                sub_xml = fetch_text(sm)
                sub_root = ET.fromstring(sub_xml)
                for el in sub_root.findall(".//{*}loc"):
                    u = (el.text or "").strip()
                    if "/store-locator/" in u and re.search(r"/\d+/?$", u):
                        store_urls.append(u)
            except Exception:
                continue
    else:
        for u in locs:
            if "/store-locator/" in u and re.search(r"/\d+/?$", u):
                store_urls.append(u)
    return sorted(set(store_urls))

def parse_store(url):
    try:
        html = fetch_text(url, timeout=20)
    except Exception:
        return None
    for m in re.finditer(r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>', html, re.S | re.I):
        try:
            data = json.loads(m.group(1).strip())
        except Exception:
            continue
        items = data if isinstance(data, list) else [data]
        for obj in items:
            if not isinstance(obj, dict):
                continue
            addr = obj.get("address")
            if not isinstance(addr, dict):
                continue
            street = str(addr.get("streetAddress") or "").strip()
            city = str(addr.get("addressLocality") or "").strip()
            prov_raw = str(addr.get("addressRegion") or "").strip().lower()
            prov = PROV_MAP.get(prov_raw, prov_raw.upper()[:2])
            postal = re.sub(r"\s+", "", str(addr.get("postalCode") or "")).upper()
            if not (street and city and prov):
                continue
            biz_name = "Pharmaprix" if prov == "QC" else "Shoppers Drug Mart"
            site = "https://pharmaprix.ca" if prov == "QC" else "https://www.shoppersdrugmart.ca"
            geo = obj.get("geo") if isinstance(obj.get("geo"), dict) else {}
            hours = ""
            oh = obj.get("openingHoursSpecification")
            if isinstance(oh, list) and oh:
                first = oh[0] if isinstance(oh[0], dict) else {}
                if first.get("opens") and first.get("closes"):
                    hours = f"{first['opens']} - {first['closes']}"
            row = {
                "business": biz_name,
                "branch_name": str(obj.get("name") or biz_name).strip(),
                "city": city,
                "province": prov,
                "address": street,
                "postal_code": postal,
                "phone": fmt_phone(obj.get("telephone")),
                "website": site,
                "source_url": url,
            }
            if hours:
                row["hours"] = hours
            if geo.get("latitude") is not None and geo.get("longitude") is not None:
                row["latitude"] = float(geo["latitude"])
                row["longitude"] = float(geo["longitude"])
            return row
    return None

if __name__ == "__main__":
    urls = get_store_urls()
    print(f"Found {len(urls)} SDM/Pharmaprix store URLs in sitemap")
    if len(urls) < 100:
        print("[SKIP] Too few store URLs found in sitemap")
        raise SystemExit(0)

    rows = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=12) as ex:
        for res in ex.map(parse_store, urls):
            if res:
                rows.append(res)

    print(f"Parsed {len(rows)} valid SDM/Pharmaprix stores")
    if len(rows) < 200:
        print("[SKIP] Too few valid stores parsed; keeping previous file")
        raise SystemExit(0)

    p = pathlib.Path(OUT_PATH)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(rows, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(p)
    print(f"[OK] Saved {len(rows)} Pharmaprix/Shoppers stores -> {OUT_PATH}")
