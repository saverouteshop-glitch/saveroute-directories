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

BATCHES = [
    [
        ("Super C", r"^Super\s*C$", "data/grocery/superc-businesses.json"),
        ("Food Basics", r"^Food\s*Basics$", "data/grocery/foodbasics-businesses.json"),
        ("Adonis", r"^(Marché\s+)?Adonis$", "data/grocery/adonis-businesses.json"),
        ("FreshCo", r"^(Chalo!\s*)?FreshCo$", "data/grocery/freshco-businesses.json"),
        ("Giant Tiger", r"^(Giant\s*Tiger|Tigre\s*Géant)$", "data/department/giant-tiger-businesses.json"),
    ],
    [
        ("Canadian Tire", r"^Canadian\s*Tire$", "data/hardware/canadian-tire-businesses.json"),
        ("Home Depot", r"^(The\s+)?Home\s*Depot$", "data/hardware/home-depot-businesses.json"),
        ("Rona", r"^Rona(\+)?$", "data/hardware/rona-businesses.json"),
        ("Home Hardware", r"^Home\s*Hardware(\s+Building\s+Centre)?$", "data/hardware/home-hardware-businesses.json"),
    ],
    [
        ("Best Buy", r"^Best\s*Buy(\s+Express)?$", "data/electronics/best-buy-businesses.json"),
        ("The Brick", r"^(The\s+)?Brick$", "data/furniture/the-brick-businesses.json"),
        ("Ameublements Tanguay", r"^(Ameublements\s+)?Tanguay$", "data/furniture/tanguay-businesses.json"),
        ("Ashley HomeStore", r"^Ashley(\s+HomeStore)?$", "data/furniture/ashley-businesses.json"),
    ],
    [
        ("Sport Chek", r"^(Sport\s*Chek|Sports\s*Experts)$", "data/sports/sportchek-sports-experts-businesses.json"),
        ("Kal Tire", r"^Kal\s*Tire$", "data/auto/kal-tire-businesses.json"),
        ("Brunet", r"^Brunet(\s+(Plus|Clinique))?$", "data/pharmacy/brunet-businesses.json"),
        ("Familiprix", r"^Familiprix(\s+(Extra|Clinique))?$", "data/pharmacy/familiprix-businesses.json"),
        ("Uniprix", r"^Uniprix(\s+Clinique)?$", "data/pharmacy/uniprix-businesses.json"),
        ("Rexall", r"^Rexall(\s+Pharma\s+Plus)?$", "data/pharmacy/rexall-businesses.json"),
    ],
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
            with urllib.request.urlopen(req, timeout=90) as r:
                return json.loads(r.read().decode("utf-8", "replace"))
        except Exception as e:
            print(f"[WARN] Mirror {m} failed ({e}), trying next...")
            time.sleep(2)
    return None

def fetch_batch(batch):
    combined = "|".join(f"(?:{rx.strip('^$')})" for _, rx, _ in batch)
    regex_all = f"^({combined})$"
    query = f"""
    [out:json][timeout:80];
    area["ISO3166-1"="CA"][admin_level=2]->.ca;
    (
      nwr["name"~"{regex_all}",i](area.ca);
      nwr["brand"~"{regex_all}",i](area.ca);
    );
    out center tags;
    """
    payload = run_overpass(query)
    if not payload:
        print("[SKIP] Batch failed on all mirrors")
        return

    compiled = [(label, re.compile(rx, re.I), out_path, [], set()) for label, rx, out_path in batch]

    for el in payload.get("elements", []):
        tags = el.get("tags") or {}
        if tags.get("amenity") in ("fuel", "atm", "parking", "charging_station"):
            continue
        name_val = str(tags.get("name") or "").strip()
        brand_val = str(tags.get("brand") or "").strip()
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

        for label, rx, out_path, rows, seen in compiled:
            if rx.search(name_val) or rx.search(brand_val):
                osm_key = "https://" + f"www.openstreetmap.org/{el.get('type','node')}/{el.get('id','')}"
                dedup_key = f"{label}|{prov}|{city.lower()}|{address.lower()}"
                if dedup_key in seen:
                    continue
                seen.add(dedup_key)
                lat = el.get("lat") if el.get("lat") is not None else (el.get("center") or {}).get("lat")
                lon = el.get("lon") if el.get("lon") is not None else (el.get("center") or {}).get("lon")
                row = {
                    "business": label,
                    "branch_name": name_val or label,
                    "city": city,
                    "province": prov,
                    "address": address,
                    "postal_code": postal,
                    "phone": fmt_phone(tags.get("phone") or tags.get("contact:phone")),
                    "source_url": str(tags.get("website") or osm_key).strip(),
                }
                if lat is not None and lon is not None:
                    row["latitude"] = lat
                    row["longitude"] = lon
                rows.append(row)
                break

    for label, _, out_path, rows, _ in compiled:
        if not rows:
            print(f"[SKIP] {label}: 0 complete addresses")
            continue
        p = pathlib.Path(out_path)
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(rows, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        tmp.replace(p)
        print(f"[OK] {label}: saved {len(rows)} stores -> {out_path}")

if __name__ == "__main__":
    for b in BATCHES:
        fetch_batch(b)
        time.sleep(3)
