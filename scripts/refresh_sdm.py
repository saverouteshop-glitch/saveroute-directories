import json
import os
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone

OVERPASS_ENDPOINTS = [
    "https://" + "overpass-api.de" + "/api/interpreter",
    "https://" + "overpass.kumi.systems" + "/api/interpreter",
    "https://" + "maps.mail.ru" + "/osm/tools/overpass/api/interpreter",
]
OUTPUT_FILE = "data/sdm-businesses.json"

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

def fetch_osm_data(query, retries=2):
  data = urllib.parse.urlencode({"data": query.strip()}).encode("utf-8")
  headers = {
      "User-Agent": "SaveRouteDirectoryBot/1.0",
      "Content-Type": "application/x-www-form-urlencoded",
      "Accept": "application/json",
  }

  last_error = None
  for endpoint in OVERPASS_ENDPOINTS:
    for attempt in range(1, retries + 1):
      try:
        print(f"Querying {endpoint} (attempt {attempt})...")
        req = urllib.request.Request(
            endpoint, data=data, headers=headers, method="POST"
        )
        with urllib.request.urlopen(req, timeout=200) as response:
          body = response.read().decode("utf-8").strip()
          if not body.startswith("{"):
            raise ValueError(f"Non-JSON response: {body[:120]}")
          return json.loads(body)
      except Exception as e:
        last_error = e
        print(f"Failed on {endpoint} (attempt {attempt}): {e}")
        time.sleep(5 * attempt)

  raise RuntimeError(f"All Overpass endpoints failed. Last error: {last_error}")

def normalize_element(el):
  tags = el.get("tags", {})

  lat = el.get("lat") or el.get("center", {}).get("lat")
  lon = el.get("lon") or el.get("center", {}).get("lon")

  if lat is None or lon is None:
    return None

  house_num = tags.get("addr:housenumber", "").strip()
  street = tags.get("addr:street", "").strip()
  address = f"{house_num} {street}".strip()

  city = tags.get("addr:city", "").strip()
  province = tags.get("addr:province", tags.get("addr:state", "")).strip()
  postal_code = tags.get("addr:postcode", "").strip()
  phone = tags.get("phone", tags.get("contact:phone", "")).strip()
  hours = tags.get("opening_hours", "").strip()

  # Skip incomplete OSM pins that lack a street address or city
  if not address or not city:
    return None

  raw_name = tags.get("name", "Shoppers Drug Mart").strip()
  brand = (
      "Pharmaprix"
      if "pharmaprix" in raw_name.lower() or province.upper() == "QC"
      else "Shoppers Drug Mart"
  )

  return {
      "id": f"osm-{el['type']}-{el['id']}",
      "name": raw_name,
      "brand": brand,
      "address": address,
      "city": city,
      "province": province,
      "postal_code": postal_code,
      "country": "CA",
      "latitude": round(float(lat), 6),
      "longitude": round(float(lon), 6),
      "phone": phone,
      "opening_hours": hours,
      "source": "OpenStreetMap",
  }

def main():
  print("Fetching Shoppers Drug Mart / Pharmaprix locations from Overpass...")
  raw_data = fetch_osm_data(OVERPASS_QUERY)
  elements = raw_data.get("elements", [])

  stores = []
  seen_ids = set()

  for el in elements:
    store = normalize_element(el)
    if store and store["id"] not in seen_ids:
      seen_ids.add(store["id"])
      stores.append(store)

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

  print(f"Successfully saved {len(stores)} complete stores to {OUTPUT_FILE}.")

if __name__ == "__main__":
  main()
