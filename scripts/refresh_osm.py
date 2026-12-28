import json, pathlib, re, time, urllib.parse, urllib.request

OVERPASS_URL = "https://" + "overpass-api.de/api/interpreter"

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
    # Grocery
    ("Metro", r"^Metro(\s+Plus)?$", "data/grocery/metro-businesses.json", 1),
    ("Super C", r"^Super\s*C$", "data/grocery/superc-businesses.json", 1),
    ("Food Basics", r"^Food\s*Basics$", "data/grocery/foodbasics-businesses.json", 1),
    ("Adonis", r"^(Marché\s+)?Adonis$", "data/grocery/adonis-businesses.json", 1),
    ("IGA", r"^IGA(\s+(Extra|Coop|express))?$", "data/grocery/iga-businesses.json", 1),
    ("Sobeys", r"^Sobeys(\s+Extra)?$", "data/grocery/sobeys-businesses.json", 1),
    ("Safeway", r"^Safeway$", "data/grocery/safeway-businesses.json", 1),
    ("FreshCo", r"^(Chalo!\s*)?FreshCo$", "data/grocery/freshco-businesses.json", 1),
    ("Walmart", r"^Walmart(\s+Supercentre)?$", "data/grocery/walmart-businesses.json", 1),
    ("Costco", r"^Costco(\s+Wholesale)?$", "data/grocery/costco-businesses.json", 1),
    # Department & Dollar
    ("Giant Tiger", r"^(Giant\s*Tiger|Tigre\s*Géant)$", "data/department/giant-tiger-businesses.json", 1),
    ("Dollarama", r"^Dollarama$", "data/department/dollarama-businesses.json", 1),
    # Hardware & Renovation
    ("Canadian Tire", r"^Canadian\s*Tire$", "data/hardware/canadian-tire-businesses.json", 1),
    ("Home Depot", r"^(The\s+)?Home\s*Depot$", "data/hardware/home-depot-businesses.json", 1),
    ("Rona", r"^Rona(\+)?$", "data/hardware/rona-businesses.json", 1),
    ("Home Hardware", r"^Home\s*Hardware(\s+Building\s+Centre)?$", "data/hardware/home-hardware-businesses.json", 1),
    # Electronics & Office
    ("Best Buy", r"^Best\s*Buy(\s+Express)?$", "data/electronics/best-buy-businesses.json", 1),
    ("Staples", r"^(Staples|Bureau\s+en\s+Gros)$", "data/office/staples-businesses.json", 1),
    # Furniture & Appliances
    ("The Brick", r"^(The\s+)?Brick$", "data/furniture/the-brick-businesses.json", 1),
    ("Leon's", r"^(Leon's|Meubles\s+Léon)$", "data/furniture/leons-businesses.json", 1),
    ("IKEA", r"^IKEA$", "data/furniture/ikea-businesses.json", 1),
    ("Structube", r"^Structube$", "data/furniture/structube-businesses.json", 1),
    ("JYSK", r"^JYSK$", "data/furniture/jysk-businesses.json", 1),
    ("Ashley HomeStore", r"^Ashley(\s+HomeStore)?$", "data/furniture/ashley-businesses.json", 1),
    ("Ameublements Tanguay", r"^(Ameublements\s+)?Tanguay$", "data/furniture/tanguay-businesses.json", 1),
    ("Bouclair", r"^Bouclair$", "data/furniture/bouclair-businesses.json", 1),
    ("HomeSense", r"^HomeSense$", "data/furniture/homesense-businesses.json", 1),
    ("Sleep Country", r"^(Sleep\s+Country(\s+Canada)?|Dormez-vous)$", "data/furniture/sleep-country-businesses.json", 1),
    # Sports, Pet & Auto
    ("Sport Chek", r"^(Sport\s*Chek|Sports\s*Experts)$", "data/sports/sportchek-sports-experts-businesses.json", 1),
    ("PetSmart", r"^PetSmart$", "data/pet/petsmart-businesses.json", 1),
    ("Pet Valu", r"^Pet\s*Valu$", "data/pet/pet-valu-businesses.json", 1),
    ("NAPA Auto Parts", r"^NAPA(\s+(Auto\s+Parts|Pièces\s+d'auto))?$", "data/auto/napa-businesses.json", 1),
    ("Kal Tire", r"^Kal\s*Tire$", "data/auto/kal-tire-businesses.json", 1),
]

def fmt_phone(raw):
    d = re.sub(r"\D", "", str(raw or ""))
    if len(d) == 11 and d.startswith("1"):
        d = d[1:]
    return f"{d[:3]} {d[3:6]}-{d[6:]}" if len(d) == 10 else str(raw or "").strip()

def fetch_chain(label, regex_pattern, out_path, min_count):
    query = f"""
    [out:json][timeout:60];
    area["ISO3166-1"="CA"][admin_level=2]->.ca;
    (
      nwr["name"~"{regex_pattern}",i](area.ca);
      nwr["brand"~"{regex_pattern}",i](area.ca);
    );
    out center tags;
    """
    data = urllib.parse.urlencode({"data": query}).encode("utf-8")
    req = urllib.request.Request(OVERPASS_URL, data=data, headers={
        "User-Agent": "SaveRouteDirectoryBot/1.0 (https://" + "saveroute.shop)"
    })
    try:
        with urllib.request.urlopen(req, timeout=75) as r:
            payload = json.loads(r.read().decode("utf-8", "replace"))
    except Exception as e:
        print(f"[SKIP] {label}: Overpass fetch failed ({e})")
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
        osm_key = "https://" + f"www.openstreetmap.org/{el.get('type','node')}/{el.get('id','')}"
        dedup_key = f"{label}|{prov}|{city.lower()}|{address.lower()}"
        if dedup_key in seen:
            continue
        seen.add(dedup_key)
        lat = el.get("lat") if el.get("lat") is not None else (el.get("center") or {}).get("lat")
        lon = el.get("lon") if el.get("lon") is not None else (el.get("center") or {}).get("lon")
        row = {
            "business": label,
            "branch_name": str(tags.get("name") or label).strip(),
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

    if len(rows) < min_count:
        print(f"[SKIP] {label}: only {len(rows)} complete addresses")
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
        time.sleep(2)
