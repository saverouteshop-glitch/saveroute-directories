from datetime import datetime, timezone
import json
import os
import time
import urllib.parse
import urllib.request

OUTPUT_FILE = "data/sdm-businesses.json"

# AllThePlaces pulls directly from Shoppers Drug Mart & Pharmaprix's official store locator APIs
ATP_SPIDERS = [
    ("shoppers_drug_mart_ca", "Shoppers Drug Mart"),
    ("pharmaprix_ca", "Pharmaprix"),
]
ATP_LATEST_URL = "https://" + "data.alltheplaces.xyz" + "/runs/latest.json"

OVERPASS_ENDPOINTS = [
    "https://" + "overpass-api.de" + "/api/interpreter",
    "https://" + "overpass.kumi.systems" + "/api/interpreter",
    "https://" + "maps.mail.ru" + "/osm/tools/overpass/api/interpreter",
]

OVERPASS_QUERY = """
[out:json][timeout:180];
area["ISO3166-1"="CA"]->.canada;
(
  node["brand:wikidata"="Q1847747"](area.canada);
  way["brand:wikidata"="Q1847747"](area.canada);
  relation["brand:wikidata"="Q1847747"](area.canada);
  node["name"~"^(Shoppers Drug Mart|Pharmaprix)$",i](area.canada);
  way["name"~"^(Shoppers Drug Mart|Pharmaprix)$",i](area.canada);
);
out center;
"""

HEADERS = {
    "User-Agent": "SaveRouteDirectoryBot/1.0",
    "Accept": "application/json, text/plain, */*",
}


def fetch_json(url, data=None, retries=3, timeout=60):
  req_headers = dict(HEADERS)
  if data is not None:
    req_headers["Content-Type"] = "application/x-www-form-urlencoded"

  last_err = None
  for attempt in range(1, retries + 1):
    try:
      req = urllib.request.Request(
          url,
          data=data,
          headers=req_headers,
          method="POST" if data is not None else "GET",
      )
      with urllib.request.urlopen(req, timeout=timeout) as resp:
        body = resp.read().decode("utf-8").strip()
        if not body.startswith("{"):
          raise ValueError(f"Non-JSON response: {body[:120]}")
        return json.loads(body)
    except Exception as e:
      last_err = e
      print(f"Attempt {attempt} failed for {url}: {e}")
      time.sleep(3 * attempt)
  raise last_err


def fetch_from_alltheplaces():
  print("Checking latest AllThePlaces run for official SDM/Pharmaprix data...")
  latest = fetch_json(ATP_LATEST_URL)
  output_url = latest.get("output_url", "")
  if not output_url:
    raise ValueError("Missing output_url in AllThePlaces latest.json")

  base_url = output_url.rsplit("/", 1)[0]
  stores = []
  seen_keys = set()

  for spider_name, default_brand in ATP_SPIDERS:
    geojson_url = f"{base_url}/output/{spider_name}.geojson"
    print(f"Fetching {geojson_url}...")
    try:
      geojson = fetch_json(geojson_url, retries=2, timeout=90)
    except Exception as e:
      print(f"Could not fetch {spider_name}: {e}")
      continue

    for feat in geojson.get("features", []):
      props = feat.get("properties") or {}
      geom = feat.get("geometry") or {}
      coords = geom.get("coordinates") or []

      lon = round(float(coords[0]), 6) if len(coords) >= 2 else None
      lat = round(float(coords[1]), 6) if len(coords) >= 2 else None

      ref = str(props.get("ref") or "").strip()
      address = (props.get("addr:street_address") or "").strip()
      city = (props.get("addr:city") or "").strip()
      province = (props.get("addr:state") or "").strip()
      postal_code = (props.get("addr:postcode") or "").strip()
      phone = (props.get("phone") or "").strip()
      hours = (props.get("opening_hours") or "").strip()
      website = (props.get("website") or "").strip()
      raw_name = (props.get("name") or default_brand).strip()

      if not address and not postal_code:
        continue

      dedup_key = (
          f"sdm-{ref}"
          if ref
          else f"{address.lower()}|{postal_code.lower()}|{lat}|{lon}"
      )
      if dedup_key in seen_keys:
        continue
      seen_keys.add(dedup_key)

      brand = (
          "Pharmaprix"
          if "pharmaprix" in raw_name.lower() or province.upper() == "QC"
          else "Shoppers Drug Mart"
      )

      stores.append({
          "id": f"sdm-{ref}" if ref else f"atp-{len(stores)+1}",
          "store_number": ref,
          "name": raw_name,
          "brand": brand,
          "address": address,
          "city": city,
          "province": province,
          "postal_code": postal_code,
          "country": "CA",
          "latitude": lat,
          "longitude": lon,
          "phone": phone,
          "opening_hours": hours,
          "url": website,
          "source": "shoppersdrugmart.ca (via AllThePlaces)",
      })

  return stores


def fetch_from_overpass():
  print("Falling back to Overpass API...")
  data = urllib.parse.urlencode({"data": OVERPASS_QUERY.strip()}).encode("utf-8")
  raw_data = None
  for endpoint in OVERPASS_ENDPOINTS:
    try:
      raw_data = fetch_json(endpoint, data=data, retries=2, timeout=200)
      break
    except Exception:
      continue

  if not raw_data:
    raise RuntimeError("All Overpass endpoints failed.")

  stores = []
  seen_ids = set()
  for el in raw_data.get("elements", []):
    tags = el.get("tags", {})
    lat = el.get("lat") or el.get("center", {}).get("lat")
    lon = el.get("lon") or el.get("center", {}).get("lon")
    if lat is None or lon is None:
      continue

    house_num = tags.get("addr:housenumber", "").strip()
    street = tags.get("addr:street", "").strip()
    address = f"{house_num} {street}".strip() or tags.get("addr:full", "").strip()
    city = (
        tags.get("addr:city")
        or tags.get("addr:town")
        or tags.get("addr:suburb")
        or ""
    ).strip()
    province = tags.get("addr:province", tags.get("addr:state", "")).strip()
    postal_code = tags.get("addr:postcode", "").strip()

    if not address and not postal_code:
      continue

    osm_id = f"osm-{el['type']}-{el['id']}"
    if osm_id in seen_ids:
      continue
    seen_ids.add(osm_id)

    raw_name = tags.get("name", "Shoppers Drug Mart").strip()
    brand = (
        "Pharmaprix"
        if "pharmaprix" in raw_name.lower() or province.upper() == "QC"
        else "Shoppers Drug Mart"
    )

    stores.append({
        "id": osm_id,
        "store_number": tags.get("ref", "").strip(),
        "name": raw_name,
        "brand": brand,
        "address": address,
        "city": city,
        "province": province,
        "postal_code": postal_code,
        "country": "CA",
        "latitude": round(float(lat), 6),
        "longitude": round(float(lon), 6),
        "phone": tags.get("phone", tags.get("contact:phone", "")).strip(),
        "opening_hours": tags.get("opening_hours", "").strip(),
        "url": tags.get("website", "").strip(),
        "source": "OpenStreetMap",
    })

  return stores


def main():
  stores = []
  try:
    stores = fetch_from_alltheplaces()
  except Exception as e:
    print(f"AllThePlaces fetch failed: {e}")

  if len(stores) < 500:
    print(f"Only got {len(stores)} stores from AllThePlaces; trying Overpass...")
    stores = fetch_from_overpass()

  stores.sort(
      key=lambda x: (
          x["province"],
          x["city"],
          x["address"],
          x["id"],
      )
  )

  os.makedirs(os.path.dirname(OUTPUT_FILE), exist_ok=True)

  output = {
      "chain": "Shoppers Drug Mart / Pharmaprix",
      "updated_at": datetime.now(timezone.utc).isoformat(),
      "count": len(stores),
      "stores": stores,
  }

  with open(OUTPUT_FILE, "w", encoding="utf-8") as f:
    json.dump(output, f, indent=2, ensure_ascii=False)

  print(f"Successfully saved {len(stores)} stores to {OUTPUT_FILE}.")


if __name__ == "__main__":
  main()
