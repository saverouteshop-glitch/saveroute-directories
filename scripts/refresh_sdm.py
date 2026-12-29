import concurrent.futures, json, pathlib, re, urllib.request, xml.etree.ElementTree as ET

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

def find_store_dict(obj):
    if isinstance(obj, dict):
        if ("streetAddress" in obj or "line1" in obj or "address1" in obj) and ("postalCode" in obj or "city" in obj or "town" in obj or "addressLocality" in obj):
            return obj
        for v in obj.values():
            found = find_store_dict(v)
            if found:
                return found
    elif isinstance(obj, list):
        for item in obj:
            found = find_store_dict(item)
            if found:
                return found
    return None

def parse_store(url):
    try:
        html = fetch_text(url, timeout=20)
    except Exception:
        return None

    m = re.search(r'<script[^>]+id=["\']__NEXT_DATA__["\'][^>]*>(.*?)</script>', html, re.S | re.I)
    if m:
        try:
            nd = json.loads(m.group(1))
            s = find_store_dict(nd)
            if s:
                street = str(s.get("streetAddress") or s.get("line1") or s.get("address1") or "").strip()
                city = str(s.get("addressLocality") or s.get("city") or s.get("town") or "").strip()
                prov_raw = str(s.get("addressRegion") or s.get("province") or s.get("region") or s.get("provinceCode") or "").strip().lower()
                prov = PROV_MAP.get(prov_raw, prov_raw.upper()[:2])
                postal = re.sub(r"\s+", "", str(s.get("postalCode") or "")).upper()
                if street and city and prov:
                    biz_name = "Pharmaprix" if prov == "QC" else "Shoppers Drug Mart"
                    site = "https://pharmaprix.ca" if prov == "QC" else "https://shoppersdrugmart.ca"
                    row = {
                        "business": biz_name,
                        "branch_name": str(s.get("name") or s.get("storeName") or biz_name).strip(),
                        "city": city,
                        "province": prov,
                        "address": street,
                        "postal_code": postal,
                        "phone": fmt_phone(s.get("telephone") or s.get("phone") or s.get("phoneNumber")),
                        "website": site,
                        "source_url": url,
                    }
                    lat = s.get("latitude") or s.get("lat")
                    lon = s.get("longitude") or s.get("lng") or s.get("lon")
                    if lat is not None and lon is not None:
                        row["latitude"] = float(lat)
                        row["longitude"] = float(lon)
                    return row
        except Exception:
            pass

    for m2 in re.finditer(r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>', html, re.S | re.I):
        try:
            data = json.loads(m2.group(1).strip())
            s = find_store_dict(data)
            if s:
                street = str(s.get("streetAddress") or "").strip()
                city = str(s.get("addressLocality") or "").strip()
                prov_raw = str(s.get("addressRegion") or "").strip().lower()
                prov = PROV_MAP.get(prov_raw, prov_raw.upper()[:2])
                postal = re.sub(r"\s+", "", str(s.get("postalCode") or "")).upper()
                if street and city and prov:
                    biz_name = "Pharmaprix" if prov == "QC" else "Shoppers Drug Mart"
                    site = "https://pharmaprix.ca" if prov == "QC" else "https://shoppersdrugmart.ca"
                    return {
                        "business": biz_name,
                        "branch_name": str(s.get("name") or biz_name).strip(),
                        "city": city,
                        "province": prov,
                        "address": street,
                        "postal_code": postal,
                        "phone": fmt_phone(s.get("telephone")),
                        "website": site,
                        "source_url": url,
                    }
        except Exception:
            pass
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
