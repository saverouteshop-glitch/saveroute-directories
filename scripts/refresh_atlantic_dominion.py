import json
import os
import re
import time
import urllib.request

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
      time.sleep(2 * attempt)
  raise last_err


def format_phone(raw_phone):
  digits = re.sub(r"\D", "", raw_phone or "")
  if len(digits) == 11 and digits.startswith("1"):
    digits = digits[1:]
  if len(digits) == 10:
    return f"{digits[:3]} {digits[3:6]}-{digits[6:]}"
  return (raw_phone or "").strip()


def discover_loblaw_spiders(base_url):
  # Check stats.json to find exact spider filenames present in this run
  stats_url = f"{base_url}/stats.json"
  try:
    stats = fetch_json(stats_url, retries=2, timeout=30)
    results = stats.get("results") or stats
    if isinstance(results, dict):
      matches = [
          name
          for name in results.keys()
          if any(k in name.lower() for k in ("loblaw", "atlantic", "dominion"))
          and "us" not in name.lower()
      ]
      if matches:
        print(f"Discovered spiders in stats.json: {matches}")
        return matches
  except Exception as e:
    print(f"Could not read stats.json ({e}), using known Loblaw spider names...")

  return [
      "loblaw_ca",
      "loblaws_ca",
      "loblaw_companies_ca",
      "atlanticsuperstore_ca",
      "dominion_stores_ca",
  ]


def main():
  print("Checking latest AllThePlaces run for Atlantic Superstore & Dominion...")
  latest = fetch_json(ATP_LATEST_URL)
  output_url = latest.get("output_url", "")
  if not output_url:
    raise ValueError("Missing output_url in AllThePlaces latest.json")

  base_url = output_url.rsplit("/", 1)[0]
  spiders = discover_loblaw_spiders(base_url)

  atlantic_stores = []
  dominion_stores = []
  seen_keys = set()

  for spider in spiders:
    geojson_url = f"{base_url}/output/{spider}.geojson"
    try:
      print(f"Fetching {geojson_url}...")
      geojson = fetch_json(geojson_url, retries=2, timeout=60)
    except Exception as e:
      print(f"Skipping {spider}: {e}")
      continue

    for feat in geojson.get("features", []):
      props = feat.get("properties") or {}
      raw_name = (props.get("name") or props.get("brand") or "").strip()
      lower_name = raw_name.lower()

      if "atlantic superstore" in lower_name or "atlanticsuperstore" in spider.lower():
        banner = "Atlantic Superstore"
      elif "dominion" in lower_name or "dominion" in spider.lower():
        banner = "Dominion"
      else:
        continue

      ref = str(props.get("ref") or "").strip()
      address = (props.get("addr:street_address") or "").strip().title()
      city = (props.get("addr:city") or "").strip().title()
      province = (props.get("addr:state") or "").strip().upper()
      postal_code = (
          (props.get("addr:postcode") or "").strip().replace(" ", "")
      )
      phone = format_phone(props.get("phone"))

      if not address or not city:
        continue
      if banner == "Dominion" and province and province != "NL":
        continue

      dedup_key = (
          f"{banner}-{ref}"
          if ref
          else f"{banner}|{address.lower()}|{city.lower()}"
      )
      if dedup_key in seen_keys:
        continue
      seen_keys.add(dedup_key)

      entry = {
          "business": banner,
          "city": city,
          "province": province,
          "address": address,
          "postal_code": postal_code,
          "phone": phone,
      }
      if banner == "Atlantic Superstore":
        atlantic_stores.append(entry)
      else:
        dominion_stores.append(entry)

  if not atlantic_stores and not dominion_stores:
    raise RuntimeError(
        "No Atlantic Superstore or Dominion records found in AllThePlaces."
    )

  for group in (atlantic_stores, dominion_stores):
    group.sort(key=lambda x: (x["province"], x["city"], x["address"]))

  os.makedirs("data", exist_ok=True)

  with open(
      "data/atlantic-superstore-businesses.json", "w", encoding="utf-8"
  ) as f:
    json.dump(atlantic_stores, f, indent=2, ensure_ascii=False)

  with open("data/dominion-businesses.json", "w", encoding="utf-8") as f:
    json.dump(dominion_stores, f, indent=2, ensure_ascii=False)

  print(
      f"Successfully saved {len(atlantic_stores)} Atlantic Superstore and"
      f" {len(dominion_stores)} Dominion locations."
  )


if __name__ == "__main__":
  main()
