from datetime import datetime, timezone
import json
import os
import time
import urllib.request

OUTPUT_FILE = "data/sdm-businesses.json"
ATP_LATEST_URL = "https://" + "data.alltheplaces.xyz" + "/runs/latest.json"

HEADERS = {
    "User-Agent": "SaveRouteDirectoryBot/1.0",
    "Accept": "application/json, text/plain, */*",
}


def fetch_json(url, retries=3, timeout=60):
  last_err = None
  for attempt in range(1, retries + 1):
    try:
      req = urllib.request.Request(url, headers=HEADERS, method="GET")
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


def main():
  print("Checking latest AllThePlaces run for official SDM/Pharmaprix data...")
  latest = fetch_json(ATP_LATEST_URL)
  output_url = latest.get("output_url", "")
  if not output_url:
    raise ValueError("Missing output_url in AllThePlaces latest.json")

  base_url = output_url.rsplit("/", 1)[0]
  geojson_url = f"{base_url}/output/shoppers_drug_mart_ca.geojson"
  print(f"Fetching {geojson_url}...")
  geojson = fetch_json(geojson_url, retries=3, timeout=90)

  stores = []
  seen_keys = set()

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
    raw_name = (props.get("name") or "Shoppers Drug Mart").strip()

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
        "source": "AllThePlaces",
    })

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
