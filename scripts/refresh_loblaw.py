import json, pathlib, re, time, urllib.request

API_HOST = "api." + "pcexpress.ca"
API_PATH = "/pcx-bff/api/v1/pickup-locations?bannerIds="
API_KEY = "C1xujSegT5j3ap3yexJjqhOfELwGKYvz"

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

BANNERS = [
    ("maxi", "Maxi", "www.maxi.ca", "data/grocery/maxi-businesses.json", 5),
    ("provigo", "Provigo", "www.provigo.ca", "data/grocery/provigo-businesses.json", 5),
    ("loblaw", "Loblaws", "www.loblaws.ca", "data/grocery/loblaws-businesses.json", 5),
    ("nofrills", "No Frills", "www.nofrills.ca", "data/grocery/nofrills-businesses.json", 5),
    ("superstore", "Real Canadian Superstore", "www.realcanadiansuperstore.ca", "data/grocery/superstore-businesses.json", 5),
    ("zehrs", "Zehrs", "www.zehrs.ca", "data/grocery/zehrs-businesses.json", 5),
    ("fortinos", "Fortinos", "www.fortinos.ca", "data/grocery/fortinos-businesses.json", 5),
    ("independent", "Your Independent Grocer", "www.yourindependentgrocer.ca", "data/grocery/independent-businesses.json", 5),
    ("valumart", "Valu-mart", "www.valumart.ca", "data/grocery/valumart-businesses.json", 5),
    ("atlanticsuperstore", "Atlantic Superstore", "www.atlanticsuperstore.ca", "data/grocery/atlantic-superstore-businesses.json", 5),
    ("dominion", "Dominion", "www.dominionstores.ca", "data/grocery/dominion-businesses.json", 5),
    ("wholesaleclub", "Wholesale Club", "www.wholesaleclub.ca", "data/grocery/wholesaleclub-businesses.json", 5),
    ("sdm", "Shoppers Drug Mart", "www.shoppersdrugmart.ca", "data/pharmacy/shoppers-pharmaprix-businesses.json", 5),
]

def fmt_phone(raw):
    d = re.sub(r"\D", "", str(raw or ""))
    if len(d) == 11 and d.startswith("1"):
        d = d[1:]
    return f"{d[:3]} {d[3:6]}-{d[6:]}" if len(d) == 10 else str(raw or "").strip()

def fetch_banner(banner_id, label, domain, out_path, min_count):
    base_url = "https://" + domain
    url = "https://" + API_HOST + API_PATH + banner_id
    req = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "en-CA,en;q=0.9,fr-CA;q=0.8",
        "Origin": base_url,
        "Referer": base_url + "/",
        "Site-Banner": banner_id,
        "x-apikey": API_KEY,
    })
    try:
        with urllib.request.urlopen(req, timeout=35) as r:
            items = json.loads(r.read().decode("utf-8", "replace"))
    except Exception as e:
        print(f"[SKIP] {label}: fetch failed ({e})")
        return

    if not isinstance(items, list):
        print(f"[SKIP] {label}: unexpected payload")
        return

    rows = []
    seen = set()
    for s in items:
        if not isinstance(s, dict):
            continue
        addr_obj = s.get("address") or {}
        prov_raw = str(addr_obj.get("region") or "").strip().lower()
        prov = PROV_MAP.get(prov_raw, prov_raw.upper()[:2])
        city = str(addr_obj.get("town") or "").strip()
        line1 = str(addr_obj.get("line1") or "").strip()
        line2 = str(addr_obj.get("line2") or "").strip()
        address = f"{line1}, {line2}".strip(", ") if line2 else line1
        postal = re.sub(r"\s+", "", str(addr_obj.get("postalCode") or "")).upper()
        store_id = str(s.get("storeId") or s.get("pickupLocationId") or "").strip()
        if not (city and prov and address):
            continue
        biz_name = "Pharmaprix" if (banner_id == "sdm" and prov == "QC") else label
        site_domain = "https://pharmaprix.ca" if biz_name == "Pharmaprix" else base_url
        source_url = f"{site_domain}/store-locator/details/{store_id}" if store_id else site_domain
        if source_url in seen:
            continue
        seen.add(source_url)
        geo = s.get("geoPoint") or {}
        open_data = s.get("openNowResponseData") or {}
        hours_str = str(open_data.get("hours") or "").strip()
        row = {
            "business": biz_name,
            "branch_name": str(s.get("name") or "").strip(),
            "city": city,
            "province": prov,
            "address": address,
            "postal_code": postal,
            "phone": fmt_phone(s.get("orderContactNumber")),
            "website": site_domain,
            "source_url": source_url,
        }
        if hours_str:
            row["hours"] = hours_str
        if geo.get("latitude") is not None and geo.get("longitude") is not None:
            row["latitude"] = geo["latitude"]
            row["longitude"] = geo["longitude"]
        rows.append(row)

    if len(rows) < min_count:
        print(f"[SKIP] {label}: only {len(rows)} valid stores (expected >= {min_count}); keeping previous file")
        return

    p = pathlib.Path(out_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(rows, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(p)
    print(f"[OK] {label}: saved {len(rows)} stores -> {out_path}")

if __name__ == "__main__":
    for b in BANNERS:
        fetch_banner(*b)
        time.sleep(1.5)
