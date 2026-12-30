import json
import os
import re
import time
import urllib.request

ATP_LATEST_URL = "https://" + "data.alltheplaces.xyz" + "/runs/latest.json"

BANNERS = [
    (
        "atlantic_superstore_ca",
        "Atlantic Superstore",
        "data/atlantic-superstore-businesses.json",
    ),
    (
        "dominion_ca",
        "Dominion",
        "data/dominion-businesses.json",
    ),
]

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

def format_phone(raw_phone):
  digits = re.sub(r"\D", "", raw_phone or "")
  if len(digits) == 11 and digits.startswith("1"):
    digits = digits[1:]
  if len(digits) == 10:
    return f"{digits[:3]} {digits[3:6]}-{digits[6:]}"
  return (raw_phone or "").strip()

def main():
  print("Checking latest AllThePlaces run for Atlantic Superstore & Dominion...")
  latest = fetch_json(ATP_LATEST_URL)
  output_url = latest.get("output_url", "")
  if not output_url:
    raise ValueError("Missing output_url in AllThePlaces latest.json")

  base_url = output_url.rsplit("/", 1)[0]
  os.makedirs("data", exist_ok=True)

  for spider_name, default_brand, output_file in BANNERS:
    geojson_url = f"{base_url}/output/{spider_name}.geojson"
    print(f"Fetching {geojson_url}...")
    geojson = fetch_json(geojson_url, retries=3, timeout=90)

    stores = []
    seen_keys = set()

    for feat in geojson.get("features", []):
      props = feat.get("properties") or {}

      ref = str(props.get("ref") or "").strip()
      address = (props.get("addr:street_address") or "").strip().title()
      city = (props.get("addr:city") or "").strip().title()
      province = (props.get("addr:state") or "").strip().upper()
      postal_code = (
          (props.get("addr:postcode") or "").strip().replace(" ", "")
      )
      phone = format_phone(props.get("phone"))
      raw_name = (props.get("name") or default_brand).strip()

      if not address or not city:
        continue

      dedup_key = (
          f"{spider_name}-{ref}"
          if ref
          else f"{address.lower()}|{city.lower()}|{postal_code.lower()}"
      )
      if dedup_key in seen_keys:
        continue
      seen_keys.add(dedup_key)

      stores.append({
          "business": raw_name or default_brand,
          "city": city,
          "province": province,
          "address": address,
          "postal_code": postal_code,
          "phone": phone,
      })

    stores.sort(key=lambda x: (x["province"], x["city"], x["address"]))

    with open(output_file, "w", encoding="utf-8") as f:
      json.dump(stores, f, indent=2, ensure_ascii=False)

    print(f"Successfully saved {len(stores)} stores to {output_file}.")

if __name__ == "__main__":
  main()
