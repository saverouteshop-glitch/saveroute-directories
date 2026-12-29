import json, pathlib, re, time, urllib.parse, urllib.request

MIRRORS = [
    "https://" + "overpass-api.de/api/interpreter",
    "https://" + "overpass.kumi.systems/api/interpreter",
]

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

POSTAL_PREFIX_PROV = {
    "A": "NL", "B": "NS", "C": "PE", "E": "NB",
    "G": "QC", "H": "QC", "J": "QC",
    "K": "ON", "L": "ON", "M": "ON", "N": "ON", "P": "ON",
    "R": "MB", "S": "SK", "T": "AB", "V": "BC",
    "X": "NT", "Y": "YT",
}

CHAINS = [
    ("Super C", ["Super C"], "www.superc.ca", "data/grocery/superc-businesses.json"),
    ("Food Basics", ["Food Basics"], "www.foodbasics.ca", "data/grocery/foodbasics-businesses.json"),
    ("Adonis", ["Adonis", "Marché Adonis"], "www.groupeadonis.ca", "data/grocery/adonis-businesses.json"),
    ("FreshCo", ["FreshCo", "Chalo! FreshCo"], "https://freshco.com", "data/grocery/freshco-businesses.json"),
    ("Giant Tiger", ["Giant Tiger", "Tigre Géant"], "https://gianttiger.com", "data/department/giant-tiger-businesses.json"),
    ("Canadian Tire", ["Canadian Tire"], "www.canadiantire.ca", "data/hardware/canadian-tire-businesses.json"),
    ("Home Depot", ["The Home Depot", "Home Depot"], "www.homedepot.ca", "data/hardware/home-depot-businesses.json"),
    ("Rona", ["Rona", "RONA", "Rona+", "RONA+"], "www.rona.ca", "data/hardware/rona-businesses.json"),
    ("Home Hardware", ["Home Hardware", "Home Hardware Building Centre"], "www.homehardware.ca", "data/hardware/home-hardware-businesses.json"),
    ("Best Buy", ["Best Buy", "Best Buy Express"], "www.bestbuy.ca", "data/electronics/best-buy-businesses.json"),
    ("The Brick", ["The Brick", "Brick"], "https://thebrick.com", "data/furniture/the-brick-businesses.json"),
    ("Ameublements Tanguay", ["Ameublements Tanguay", "Tanguay"], "www.tanguay.ca", "data/furniture/tanguay-businesses.json"),
    ("Ashley HomeStore", ["Ashley HomeStore", "Ashley"], "www.ashleyhomestore.ca", "data/furniture/ashley-businesses.json"),
    ("Sport Chek", ["Sport Chek", "Sports Experts"], "www.sportchek.ca", "data/sports/sportchek-sports-experts-businesses.json"),
    ("Kal Tire", ["Kal Tire"], "https://kaltire.com", "data/auto/kal-tire-businesses.json"),
    ("Brunet", ["Brunet", "Brunet Plus", "Brunet Clinique"], "www.brunet.ca", "data/pharmacy/brunet-businesses.json"),
    ("Familiprix", ["Familiprix", "Familiprix Extra", "Familiprix Clinique"], "https://familiprix.com", "data/pharmacy/familiprix-businesses.json"),
    ("Uniprix", ["Uniprix", "Uniprix Clinique"], "https://uniprix.com", "data/pharmacy/uniprix-businesses.json"),
    ("Rexall", ["Rexall", "Rexall Pharma Plus"], "www.rexall.ca", "data/pharmacy/rexall-businesses.json"),
]

def fmt_phone(raw):
    d = re.sub(r"\D", "", str(raw or ""))
    if len(d) == 11 and d.startswith("1"):
        d = d[1:]
    return f"{d[:3]} {d[3:6]}-{d[6:]}" if len(d) == 10 else str(raw or "").strip()

def run_overpass(query):
    data = urllib.parse.urlencode({"data": query}).encode("utf-8")
    for m in MIRRORS:
        req = urllib.request.Request(m, data=data, headers={
            "User-Agent": "SaveRouteDirectoryBot/1.0 (https://" + "saveroute.shop)"
        })
        try:
            with urllib.request.urlopen(req, timeout=45) as r:
                return json.loads(r.read().decode("utf-8", "replace"))
        except Exception as e:
            print(f"[WARN] {m} failed ({e})")
            time.sleep(1)
    return None

def fetch_chain(label, names, domain, out_path):
    default_site = "https://" + domain
    clauses = []
    for n in names:
        clauses.append(f'nwr["brand"="{n}"](area.ca);')
        clauses.append(f'nwr["name"="{n}"](area.ca);')
    query = f'[out:json][timeout:40];area["ISO3166-1"="CA"][admin_level=2]->.ca;({"".join(clauses)});out center tags;'
    payload = run_overpass(query)
    if not payload:
        print(f"[SKIP] {label}: Overpass unavailable")
        return

    rows = []
    seen = set()
    for el in payload.get("elements", []):
        tags = el.get("tags") or {}
        if tags.get("amenity") in ("fuel", "atm", "parking", "charging_station"):
            continue
        street = str(tags.get("addr:street") or "").strip()
        num = str(tags.get("addr:housenumber") or "").strip()
        address = f"{num} {street}".strip() if num else street
        city = str(tags.get("addr:city") or tags.get("addr:town") or tags.get("addr:municipality") or "").strip()
        postal = re.sub(r"\s+", "", str(tags.get("addr:postcode") or "")).upper()
        prov_raw = str(tags.get("addr:province") or tags.get("addr:state") or "").strip().lower()
        prov = PROV_MAP.get(prov_raw, prov_raw.upper()[:2] if len(prov_raw) == 2 else "")
        if not prov and postal:
            prov = POSTAL_PREFIX_PROV.get(postal[0], "")
        if not (address and city and prov):
            continue
        dedup_key = f"{label}|{prov}|{city.lower()}|{address.lower()}"
        if dedup_key in seen:
            continue
        seen.add(dedup_key)
        lat = el.get("lat") if el.get("lat") is not None else (el.get("center") or {}).get("lat")
        lon = el.get("lon") if el.get("lon") is not None else (el.get("center") or {}).get("lon")
        site = str(tags.get("website") or tags.get("contact:website") or default_site).strip()
        hours_str = str(tags.get("opening_hours") or "").strip()
        row = {
            "business": label,
            "branch_name": str(tags.get("name") or label).strip(),
            "city": city,
            "province": prov,
            "address": address,
            "postal_code": postal,
            "phone": fmt_phone(tags.get("phone") or tags.get("contact:phone")),
            "website": site,
            "source_url": site,
        }
        if hours_str:
            row["hours"] = hours_str
        if lat is not None and lon is not None:
            row["latitude"] = lat
            row["longitude"] = lon
        rows.append(row)

    if not rows:
        print(f"[SKIP] {label}: 0 complete addresses")
        return

    p = pathlib.Path(out_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(rows, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(p)
    print(f"[OK] {label}: saved {len(rows)} stores -> {out_path}")

if __name__ == "__main__":
    for c in CHAINS:
        fetch_chain(*c)
        time.sleep(1.5)
