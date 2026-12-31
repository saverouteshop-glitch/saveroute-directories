import asyncio
import json
import os
import re
import time
import requests
from playwright.async_api import async_playwright

OUTPUT_DIRS = ["data", "data/grocery"]

ATP_LATEST_URL = "https://" + "alltheplaces-data.openaddresses.io/runs/latest.json"

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Accept": "application/json,*/*;q=0.8",
}

BRANDS = [
    {
        "slug": "atlantic-superstore",
        "brand_name": "Atlantic Superstore",
        "provinces": {"NB", "NS", "PE"},
        "keywords": ("atlantic superstore", "superstore"),
    },
    {
        "slug": "dominion",
        "brand_name": "Dominion",
        "provinces": {"NL"},
        "keywords": ("dominion",),
    },
]


def normalize_province(raw: str) -> str:
    val = (raw or "").strip().upper()
    mapping = {
        "NEW BRUNSWICK": "NB",
        "NOUVEAU-BRUNSWICK": "NB",
        "NOVA SCOTIA": "NS",
        "NOUVELLE-ÉCOSSE": "NS",
        "PRINCE EDWARD ISLAND": "PE",
        "ÎLE-DU-PRINCE-ÉDOUARD": "PE",
        "NEWFOUNDLAND AND LABRADOR": "NL",
        "TERRE-NEUVE-ET-LABRADOR": "NL",
    }
    return mapping.get(val, val)


def format_phone(raw_phone: str) -> str:
    digits = re.sub(r"\D", "", raw_phone or "")
    if len(digits) == 11 and digits.startswith("1"):
        digits = digits[1:]
    if len(digits) == 10:
        return f"{digits[:3]}-{digits[3:6]}-{digits[6:]}"
    return (raw_phone or "").strip()


def parse_rendered_text(text: str) -> tuple[str, str]:
    clean = re.sub(r"\s+", " ", text or "").strip()

    phone = ""
    phone_match = re.search(
        r"(?:Store\s+Telephone|Store\s*(?:&|and)\s*PC\s*Express\s*phone|Telephone)\s*[:\-]?\s*(\+?1?[\s\-\.\(\)]*\d{3}[\s\-\.\)]*\d{3}[\s\-\.]*\d{4})",
        clean,
        flags=re.I,
    )
    if phone_match:
        phone = format_phone(phone_match.group(1))

    hours = ""
    days_matches = re.findall(
        r"(Sunday|Monday|Tuesday|Wednesday|Thursday|Friday|Saturday)\s*[:\-]?\s*([0-9]{1,2}:[0-9]{2}\s*[AP]M\s*(?:-|to|–)\s*[0-9]{1,2}:[0-9]{2}\s*[AP]M|Closed)",
        clean,
        flags=re.I,
    )
    if days_matches:
        seen_days = {}
        for day, span in days_matches:
            key = day[:3].capitalize()
            if key not in seen_days:
                seen_days[key] = "Closed" if "closed" in span.lower() else re.sub(r"\s+", " ", span).strip()
        if seen_days:
            hours = "; ".join(f"{d}: {s}" for d, s in seen_days.items())

    return phone, hours


async def enrich_with_browser(records: list) -> list:
    for rec in records:
        rec.setdefault("opening_hours", "")

    sem = asyncio.Semaphore(5)

    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        context = await browser.new_context(
            user_agent=HEADERS["User-Agent"],
            locale="en-CA",
        )

        # Block images/fonts/media to keep page loads fast
        await context.route(
            "**/*",
            lambda route: route.abort()
            if route.request.resource_type in {"image", "media", "font"}
            else route.continue_(),
        )

        async def process_record(rec: dict) -> None:
            url = rec.get("website", "").strip()
            if not url:
                return
            async with sem:
                page = await context.new_page()
                try:
                    await page.goto(url, wait_until="domcontentloaded", timeout=25000)
                    try:
                        await page.wait_for_selector("text=/Sunday|Monday|Telephone/i", timeout=8000)
                    except Exception:
                        await page.wait_for_timeout(2500)

                    body_text = await page.inner_text("body")
                    phone, hours = parse_rendered_text(body_text)
                    if phone:
                        rec["phone"] = phone
                    if hours:
                        rec["opening_hours"] = hours
                except Exception:
                    pass
                finally:
                    await page.close()

        await asyncio.gather(*(process_record(r) for r in records))
        await browser.close()

    return records


def fetch_from_alltheplaces_stats(brand: dict) -> list:
    resp = requests.get(ATP_LATEST_URL, headers=HEADERS, timeout=30)
    resp.raise_for_status()
    latest = resp.json()

    output_url = latest.get("output_url", "")
    run_base = output_url.rsplit("/", 1)[0]
    stats_url = latest.get("stats_url") or f"{run_base}/stats.json"

    spider_names = []
    s_resp = requests.get(stats_url, headers=HEADERS, timeout=30)
    if s_resp.ok:
        stats_data = s_resp.json()
        results = stats_data.get("results") if isinstance(stats_data, dict) else stats_data
        if isinstance(results, list):
            for entry in results:
                name = entry.get("spider") or entry.get("name") or ""
                if any(k in name.lower() for k in ("loblaw", "superstore", "dominion", "newfoundland", "atlantic")):
                    spider_names.append(name)

    records = []
    seen = set()

    for spider in dict.fromkeys(spider_names):
        url = f"{run_base}/output/{spider}.geojson"
        try:
            g_resp = requests.get(url, headers=HEADERS, timeout=60)
            if not g_resp.ok:
                continue
            geojson = g_resp.json()
        except Exception as exc:
            print(f"ATP spider '{spider}' failed: {exc}")
            continue

        for feat in geojson.get("features", []):
            props = feat.get("properties") or {}
            geom = feat.get("geometry") or {}
            coords = geom.get("coordinates") or []
            if len(coords) < 2:
                continue

            prov = normalize_province(props.get("addr:state") or "")
            if prov not in brand["provinces"]:
                continue

            raw_name = (props.get("name") or props.get("brand") or "").strip()
            if not any(k in raw_name.lower() for k in brand["keywords"]):
                continue

            ref = str(props.get("ref") or f"{coords[1]},{coords[0]}")
            if ref in seen:
                continue
            seen.add(ref)

            records.append(
                {
                    "id": f"atp-{brand['slug']}-{ref}",
                    "store_number": str(props.get("ref") or ""),
                    "name": raw_name or brand["brand_name"],
                    "brand": brand["brand_name"],
                    "category": "Grocery",
                    "address": (props.get("addr:street_address") or "").strip(),
                    "city": (props.get("addr:city") or "").strip(),
                    "province": prov,
                    "postal_code": (props.get("addr:postcode") or "").strip(),
                    "phone": format_phone(props.get("phone") or ""),
                    "opening_hours": (props.get("opening_hours") or "").strip(),
                    "website": (props.get("website") or "").strip(),
                    "lat": round(float(coords[1]), 6),
                    "lng": round(float(coords[0]), 6),
                    "source": "AllThePlaces",
                }
            )

    return records


def main() -> None:
    for out_dir in OUTPUT_DIRS:
        os.makedirs(out_dir, exist_ok=True)

    for brand in BRANDS:
        print(f"Fetching {brand['brand_name']} from AllThePlaces stats...")
        records = fetch_from_alltheplaces_stats(brand)

        if not records:
            raise RuntimeError(f"0 records fetched for {brand['brand_name']}; aborting.")

        print(f"Rendering official pages for {len(records)} {brand['brand_name']} stores...")
        records = asyncio.run(enrich_with_browser(records))

        enriched_phones = sum(1 for r in records if r.get("phone"))
        enriched_hours = sum(1 for r in records if r.get("opening_hours"))
        print(f"Enriched {enriched_phones}/{len(records)} phones and {enriched_hours}/{len(records)} hours for {brand['brand_name']}")

        records.sort(key=lambda r: (r["province"], r["city"], r["address"]))
        filename = f"{brand['slug']}-businesses.json"

        for out_dir in OUTPUT_DIRS:
            out_path = os.path.join(out_dir, filename)
            with open(out_path, "w", encoding="utf-8") as f:
                json.dump(records, f, indent=2, ensure_ascii=False)
            print(f"Wrote {len(records)} records to {out_path}")

        time.sleep(1)


if __name__ == "__main__":
    main()
