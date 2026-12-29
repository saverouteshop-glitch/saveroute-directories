from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
import gzip
import json
import os
import re
import time
import urllib.request
import xml.etree.ElementTree as ET

SITEMAP_INDEX_URLS = [
    "https://shoppersdrugmart.ca",
    "https://shoppersdrugmart.ca",
]
OUTPUT_FILE = "data/sdm-businesses.json"
MAX_WORKERS = 10

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-CA,en;q=0.9",
}


def fetch_bytes(url, retries=3, timeout=30):
  for attempt in range(1, retries + 1):
    try:
      req = urllib.request.Request(url, headers=HEADERS)
      with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
        if url.endswith(".gz") or resp.headers.get("Content-Encoding") == "gzip":
          raw = gzip.decompress(raw)
        return raw
    except Exception as e:
      if attempt == retries:
        raise
      time.sleep(1.5 * attempt)


def parse_xml_locs(xml_bytes):
  root = ET.fromstring(xml_bytes)
  locs = []
  for elem in root.iter():
    if elem.tag.endswith("loc") and elem.text:
      locs.append(elem.text.strip())
  return locs


def discover_store_urls():
  store_urls = set()
  visited_sitemaps = set()
  queue = list(SITEMAP_INDEX_URLS)

  while queue:
    sm_url = queue.pop(0)
    if sm_url in visited_sitemaps:
      continue
    visited_sitemaps.add(sm_url)

    try:
      xml_bytes = fetch_bytes(sm_url)
      locs = parse_xml_locs(xml_bytes)
    except Exception as e:
      print(f"Skipping sitemap {sm_url}: {e}")
      continue

    for loc in locs:
      lower = loc.lower()
      if lower.endswith(".xml") or lower.endswith(".xml.gz"):
        if "store" in lower or "sitemap" in lower:
          queue.append(loc)
      elif re.search(r"/store-locator/store/\d+/?$", lower):
        # Normalize to canonical English store URL
        store_id = re.search(r"/store-locator/store/(\d+)", lower).group(1)
        store_urls.add(
            f"https://www.shoppersdrugmart.ca/en/store-locator/store/{store_id}"
        )

  return sorted(store_urls)


def extract_json_ld(html_text):
  scripts = re.findall(
      r'<script[^>]*type=["\']application/ld\+json["\'][^>]*>(.*?)</script>',
      html_text,
      flags=re.DOTALL | re.IGNORECASE,
  )
  for raw_json in scripts:
    try:
      data = json.loads(raw_json.strip())
      items = data if isinstance(data, list) else [data]
      for item in items:
        if isinstance(item, dict) and item.get("@type") in (
            "Pharmacy",
            "Store",
            "LocalBusiness",
            "DrugStore",
        ):
          return item
    except Exception:
      continue
  return None


def parse_store_page(url):
  store_num = url.rstrip("/").split("/")[-1]
  try:
    html = fetch_bytes(url, retries=2, timeout=25).decode("utf-8", errors="ignore")
  except Exception:
    return None

  ld = extract_json_ld(html)
  if not ld:
    return None

  addr = ld.get("address") or {}
  geo = ld.get("geo") or {}

  street = (addr.get("streetAddress") or "").strip()
  city = (addr.get("addressLocality") or "").strip()
  province = (addr.get("addressRegion") or "").strip()
  postal_code = (addr.get("postalCode") or "").strip()

  if not street and not postal_code:
    return None

  lat = geo.get("latitude")
  lon = geo.get("longitude")
  phone = (ld.get("telephone") or "").strip()
  raw_name = (ld.get("name") or f"Shoppers Drug Mart #{store_num}").strip()

  hours_spec = ld.get("openingHoursSpecification") or []
  hours_parts = []
  if isinstance(hours_spec, list):
    for h in hours_spec:
      if not isinstance(h, dict):
        continue
      days = h.get("dayOfWeek", "")
      if isinstance(days, list):
        days = ",".join(d.split("/")[-1][:3] for d in days)
      elif isinstance(days, str):
        days = days.split("/")[-1][:3]
      opens = h.get("opens", "")
      closes = h.get("closes", "")
      if days and opens and closes:
        hours_parts.append(f"{days} {opens}-{closes}")

  brand = (
      "Pharmaprix"
      if "pharmaprix" in raw_name.lower() or province.upper() == "QC"
      else "Shoppers Drug Mart"
  )

  return {
      "id": f"sdm-{store_num}",
      "store_number": store_num,
      "name": raw_name,
      "brand": brand,
      "address": street,
      "city": city,
      "province": province,
      "postal_code": postal_code,
      "country": "CA",
      "latitude": round(float(lat), 6) if lat is not None else None,
      "longitude": round(float(lon), 6) if lon is not None else None,
      "phone": phone,
      "opening_hours": "; ".join(hours_parts),
      "url": url,
      "source": "shoppersdrugmart.ca",
  }


def main():
  print("Discovering official store URLs from shoppersdrugmart.ca sitemap...")
  store_urls = discover_store_urls()
  print(f"Found {len(store_urls)} store URLs. Fetching store details...")

  stores = []
  with ThreadPoolExecutor(max_workers=MAX_WORKERS) as pool:
    futures = {pool.submit(parse_store_page, url): url for url in store_urls}
    for idx, future in enumerate(as_completed(futures), 1):
      store = future.result()
      if store:
        stores.append(store)
      if idx % 200 == 0:
        print(f"Processed {idx}/{len(store_urls)} pages...")

  stores.sort(
      key=lambda x: (
          x["province"],
          x["city"],
          x["address"],
          x["store_number"],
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

  print(f"Successfully saved {len(stores)} official stores to {OUTPUT_FILE}.")


if __name__ == "__main__":
  main()
