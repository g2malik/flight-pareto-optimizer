"""
Production Kayak scraper using Playwright.
Navigates to Kayak flight URLs, waits for results, parses flight cards
into structured JSON.

Usage:
  python scrape_kayak.py <url>
  python scrape_kayak.py --all                        # scrape all multi-city permutations
  python scrape_kayak.py --perm 1                     # scrape multi-city permutation 1 only
  python scrape_kayak.py --oneway                     # scrape all 18 one-way legs (cheapest + best)
  python scrape_kayak.py --oneway-leg leg1_sfo_rom    # scrape a specific one-way leg

  Add --run-id YYYY-MM-DD to any mode to archive output under data/{run_id}/.
  Defaults to today's date.
"""
import json
import random
import re
import time
import sys
import os
from datetime import date
from playwright.sync_api import sync_playwright

USER_AGENTS = [
    'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36',
    'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36',
    'Mozilla/5.0 (Macintosh; Intel Mac OS X 14_5) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.5 Safari/605.1.15',
    'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36',
    'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36',
]

VIEWPORTS = [
    {'width': 1920, 'height': 1080},
    {'width': 1440, 'height': 900},
    {'width': 1536, 'height': 864},
    {'width': 1680, 'height': 1050},
    {'width': 1366, 'height': 768},
]

STEALTH_INIT_SCRIPT = """
Object.defineProperty(navigator, 'webdriver', { get: () => undefined });
Object.defineProperty(navigator, 'plugins', { get: () => [1, 2, 3, 4, 5] });
Object.defineProperty(navigator, 'languages', { get: () => ['en-US', 'en'] });
window.chrome = { runtime: {} };
const originalQuery = window.navigator.permissions.query;
window.navigator.permissions.query = (parameters) =>
    parameters.name === 'notifications'
        ? Promise.resolve({ state: Notification.permission })
        : originalQuery(parameters);
"""


PERM_SLUGS = {
    1: "sfo-rom-ist-ber-sfo",
    2: "sfo-rom-ber-ist-sfo",
    3: "sfo-ist-rom-ber-sfo",
    4: "sfo-ist-ber-rom-sfo",
    5: "sfo-ber-rom-ist-sfo",
    6: "sfo-ber-ist-rom-sfo",
}


def get_run_dir(script_dir, run_id):
    """Return the output directory for a given run, creating it if needed."""
    run_dir = os.path.join(script_dir, "data", run_id)
    os.makedirs(run_dir, exist_ok=True)
    return run_dir


def multicity_filename(perm_id):
    """Return the descriptive filename for a multi-city permutation."""
    slug = PERM_SLUGS.get(perm_id, f"perm{perm_id}")
    return f"multicity-perm{perm_id}-{slug}.json"


def parse_run_id_from_args(argv):
    """Extract --run-id value from argv, return (run_id, cleaned_argv)."""
    run_id = date.today().isoformat()
    cleaned = []
    skip_next = False
    for i, arg in enumerate(argv):
        if skip_next:
            skip_next = False
            continue
        if arg == "--run-id" and i + 1 < len(argv):
            run_id = argv[i + 1]
            skip_next = True
        else:
            cleaned.append(arg)
    return run_id, cleaned


def human_delay(min_s=1.5, max_s=4.0):
    """Sleep for a random human-like duration."""
    time.sleep(random.uniform(min_s, max_s))


def simulate_human(page):
    """Simulate human-like mouse movements and scrolling."""
    vw = page.viewport_size['width']
    vh = page.viewport_size['height']
    page.mouse.move(random.randint(100, vw - 100), random.randint(100, vh - 100))
    human_delay(0.3, 0.8)
    for _ in range(random.randint(1, 3)):
        page.mouse.wheel(0, random.randint(200, 600))
        human_delay(0.4, 1.0)


AIRPORT_CODES = {
    'SFO', 'ROM', 'FCO', 'CIA', 'IST', 'SAW', 'BER', 'TXL', 'SXF',
    'JFK', 'LAX', 'ORD', 'LHR', 'CDG', 'AMS', 'FRA', 'MUC', 'VIE',
    'ZRH', 'MAD', 'BCN', 'LIS', 'ATH', 'CPH', 'OSL', 'ARN', 'HEL',
    'DUB', 'MAN', 'EDI', 'BEG', 'OTP', 'SOF', 'BUD', 'WAW', 'PRG',
    'STN', 'YYZ', 'YVR', 'DOH', 'DXB', 'ADD', 'NBO', 'CAI',
}


def parse_duration(text):
    """Parse '17h 40m' or '3h 00m' into minutes."""
    h = re.search(r'(\d+)h', text)
    m = re.search(r'(\d+)m', text)
    total = 0
    if h:
        total += int(h.group(1)) * 60
    if m:
        total += int(m.group(1))
    return total


def parse_stops(text):
    """Parse 'nonstop', '1 stop', '2 stops' into int."""
    if 'nonstop' in text.lower():
        return 0
    match = re.search(r'(\d+)\s+stop', text)
    return int(match.group(1)) if match else 0


def parse_raw_text(raw_text):
    """
    Parse a flight card's raw text into structured legs.
    Pattern per leg: time_range, airline, stops_info, [layover_details], duration, FROM - TO
    """
    lines = [l.strip() for l in raw_text.split('\n') if l.strip()]
    
    legs = []
    i = 0
    
    # Skip leading labels like "Self-transfer hack"
    while i < len(lines) and not re.match(r'\d{1,2}:\d{2}\s*(am|pm)', lines[i]):
        i += 1
    
    leg_num = 0
    while i < len(lines):
        leg_num += 1
        leg = {"leg": leg_num}
        
        # Line 1: time range "5:40 pm – 8:20 pm+1"
        time_match = re.match(r'(\d{1,2}:\d{2}\s*(?:am|pm))\s*[–-]\s*(\d{1,2}:\d{2}\s*(?:am|pm))', lines[i])
        if time_match:
            leg["depart"] = time_match.group(1).replace(' ', '')
            leg["arrive"] = time_match.group(2).replace(' ', '')
            i += 1
        else:
            break
        
        # Line 2: airline "Turkish Airlines" or "Aer Lingus, Ryanair"
        if i < len(lines):
            leg["airline"] = lines[i]
            i += 1
        
        # Line 3: stops "nonstop" or "1 stop" or "2 stops"
        if i < len(lines) and ('stop' in lines[i].lower() or 'nonstop' in lines[i].lower()):
            leg["stops"] = parse_stops(lines[i])
            i += 1
        
        # Skip layover details and connection info until we find duration
        while i < len(lines):
            dur_match = re.match(r'^(\d+h\s*\d+m)$', lines[i])
            if dur_match:
                leg["duration_min"] = parse_duration(dur_match.group(1))
                i += 1
                break
            i += 1
        
        # Route line: "SFO - FCO" or "SFO\n-\nFCO"
        if i < len(lines):
            route_match = re.match(r'^([A-Z]{3})\s*$', lines[i])
            if route_match:
                leg["from"] = route_match.group(1)
                i += 1
                if i < len(lines) and lines[i] == '-':
                    i += 1
                if i < len(lines):
                    to_match = re.match(r'^([A-Z]{3})', lines[i])
                    if to_match:
                        leg["to"] = to_match.group(1)
                        i += 1
            else:
                combined = re.match(r'^([A-Z]{3})\s*-\s*([A-Z]{3})$', lines[i])
                if combined:
                    leg["from"] = combined.group(1)
                    leg["to"] = combined.group(2)
                    i += 1
        
        if "depart" in leg:
            legs.append(leg)
        
        # Skip to next time range (next leg)
        while i < len(lines) and not re.match(r'\d{1,2}:\d{2}\s*(am|pm)', lines[i]):
            if lines[i].startswith('$'):
                break
            i += 1
        
        if i < len(lines) and lines[i].startswith('$'):
            break
    
    return legs


def parse_flight_card(card):
    """Parse a Playwright element into structured flight data."""
    raw = card.inner_text()
    
    price_match = re.search(r'\$(\d[\d,]+)', raw)
    price = int(price_match.group(1).replace(',', '')) if price_match else None
    if not price:
        return None
    
    is_self_transfer = 'self-transfer' in raw.lower()
    
    fare_match = re.search(r'\$([\d,]+)\n(.+?)(?:\n|$)', raw)
    fare_type = fare_match.group(2).strip() if fare_match else None
    
    legs = parse_raw_text(raw)
    total_transit = sum(l.get("duration_min", 0) for l in legs)
    
    return {
        "price": price,
        "fare_type": fare_type,
        "is_self_transfer": is_self_transfer,
        "legs": legs,
        "total_transit_min": total_transit
    }


def scrape_url(page, url, max_wait=20):
    """Scrape a single Kayak URL with human-like behavior."""
    start = time.time()
    
    page.goto(url, wait_until='domcontentloaded', timeout=60000)
    
    human_delay(1.0, 2.5)
    simulate_human(page)
    
    try:
        page.wait_for_selector('[class*="nrc6"]', timeout=max_wait * 1000)
    except Exception:
        print(f"  Timeout waiting for results on {url[:60]}...")
        page.screenshot(path="debug_timeout.png")
        return []
    
    human_delay(2.0, 4.0)
    simulate_human(page)
    
    cards = page.query_selector_all('[class*="nrc6"]')
    print(f"  Found {len(cards)} cards in {time.time()-start:.1f}s")
    
    flights = []
    for i, card in enumerate(cards):
        try:
            flight = parse_flight_card(card)
            if flight and flight["price"]:
                flight["rank"] = i + 1
                flights.append(flight)
        except Exception as e:
            pass
    
    return flights


def scrape_permutation(perm, browser):
    """Scrape both cheapest and best URLs for one permutation."""
    ua = random.choice(USER_AGENTS)
    vp = random.choice(VIEWPORTS)

    context = browser.new_context(
        viewport=vp,
        user_agent=ua,
        locale='en-US',
        timezone_id='America/Los_Angeles',
        geolocation={'longitude': -122.4194, 'latitude': 37.7749},
        permissions=['geolocation'],
    )
    page = context.new_page()
    page.add_init_script(STEALTH_INIT_SCRIPT)
    
    result = {
        "permutation_id": perm["id"],
        "route": perm["route"],
    }
    
    for sort_key in ["cheapest", "best"]:
        url = perm[sort_key]
        sort_val = "price_a" if sort_key == "cheapest" else "bestflight_a"
        print(f"Scraping perm {perm['id']} {sort_key} (viewport {vp['width']}x{vp['height']})...")
        
        flights = scrape_url(page, url)
        result[sort_key] = {
            "sort": sort_val,
            "url": url,
            "flights": flights
        }
        
        human_delay(3, 8)
    
    context.close()
    return result


def progress_bar(current, total, label="", width=30):
    """Print a simple progress bar."""
    pct = current / total * 100
    filled = int(width * current / total)
    bar = "█" * filled + "░" * (width - filled)
    print(f"\n{'='*60}")
    print(f"  [{bar}] {pct:.0f}%  ({current}/{total}) {label}")
    print(f"{'='*60}")


def scrape_oneway_leg(leg, browser):
    """Scrape both cheapest and best URLs for one one-way leg."""
    ua = random.choice(USER_AGENTS)
    vp = random.choice(VIEWPORTS)

    context = browser.new_context(
        viewport=vp,
        user_agent=ua,
        locale='en-US',
        timezone_id='America/Los_Angeles',
        geolocation={'longitude': -122.4194, 'latitude': 37.7749},
        permissions=['geolocation'],
    )
    page = context.new_page()
    page.add_init_script(STEALTH_INIT_SCRIPT)

    result = {
        "id": leg["id"],
        "route": leg["route"],
        "date": leg["date"],
    }

    for sort_key in ["cheapest", "best"]:
        url = leg[sort_key]
        sort_val = "price_a" if sort_key == "cheapest" else "bestflight_a"
        print(f"  → {sort_key} (viewport {vp['width']}x{vp['height']})...")

        flights = scrape_url(page, url)
        result[sort_key] = {
            "sort": sort_val,
            "url": url,
            "flights": flights
        }
        print(f"    ✓ {len(flights)} flights parsed")

        human_delay(3, 8)

    context.close()
    return result


def get_all_oneway_legs(config):
    """Extract all one-way leg entries from the config."""
    legs = []
    for group_key in ["leg1_outbound_sep01", "leg2_intercity_sep05",
                       "leg3_intercity_sep09", "leg4_return_sep13"]:
        if group_key in config["one_way"]:
            legs.extend(config["one_way"][group_key]["flights"])
    return legs


def main():
    run_id, argv = parse_run_id_from_args(sys.argv)

    if len(argv) < 2:
        print("Usage:")
        print("  python scrape_kayak.py <url>                    # scrape single URL")
        print("  python scrape_kayak.py --all                     # scrape all multi-city permutations")
        print("  python scrape_kayak.py --perm 1                  # scrape permutation 1 only")
        print("  python scrape_kayak.py --oneway                  # scrape all 18 one-way legs")
        print("  python scrape_kayak.py --oneway-leg leg1_sfo_rom # scrape specific one-way leg")
        print()
        print("  Add --run-id YYYY-MM-DD to archive output (defaults to today)")
        sys.exit(1)

    script_dir = os.path.dirname(os.path.abspath(__file__))
    run_dir = get_run_dir(script_dir, run_id)
    print(f"Run ID: {run_id}  |  Output dir: {run_dir}")

    if argv[1] == '--all' or argv[1] == '--perm':
        with open(os.path.join(script_dir, 'kayak-flights.json')) as f:
            config = json.load(f)

        perms = config['multi_city']['permutations']

        if argv[1] == '--perm':
            perm_id = int(argv[2])
            perms = [p for p in perms if p['id'] == perm_id]

        total_start = time.time()
        total = len(perms)
        print(f"Multi-city scrape: {total} permutations (cheapest + best each)")
        sys.stdout.flush()

        with sync_playwright() as p:
            browser = p.chromium.launch(
                headless=True,
                args=['--disable-blink-features=AutomationControlled', '--no-sandbox']
            )

            for i, perm in enumerate(perms):
                progress_bar(i, total, f"Perm {perm['id']}  {perm['route']}")
                perm_start = time.time()

                result = scrape_permutation(perm, browser)
                outfile = os.path.join(run_dir, multicity_filename(perm['id']))
                with open(outfile, 'w') as f:
                    json.dump(result, f, indent=2)

                cheap_count = len(result['cheapest']['flights'])
                best_count = len(result['best']['flights'])
                elapsed_perm = time.time() - perm_start
                elapsed_total = time.time() - total_start
                remaining_est = (elapsed_total / (i + 1)) * (total - i - 1)
                print(f"  Saved {os.path.basename(outfile)} -> cheapest: {cheap_count}, best: {best_count} flights")
                print(f"  Perm took {elapsed_perm:.0f}s | Total {elapsed_total:.0f}s | ~{remaining_est:.0f}s remaining")
                sys.stdout.flush()

                if i < total - 1:
                    pause = random.uniform(10, 20)
                    print(f"  Cooling off {pause:.0f}s...")
                    time.sleep(pause)

            browser.close()

        progress_bar(total, total, "COMPLETE")
        total_elapsed = time.time() - total_start
        print(f"\nDone! Total time: {total_elapsed:.1f}s ({total_elapsed/60:.1f} min) for {total} permutation(s)")

    elif argv[1] in ('--oneway', '--oneway-leg'):
        with open(os.path.join(script_dir, 'kayak-flights.json')) as f:
            config = json.load(f)

        all_legs = get_all_oneway_legs(config)
        outfile = os.path.join(run_dir, 'oneway-legs.json')

        if argv[1] == '--oneway-leg':
            leg_id = argv[2]
            all_legs = [l for l in all_legs if l['id'] == leg_id]
            if not all_legs:
                print(f"Leg '{leg_id}' not found.")
                sys.exit(1)

        # Load any previously scraped results so we can resume
        existing = {}
        if os.path.exists(outfile):
            with open(outfile) as f:
                for item in json.load(f):
                    existing[item['id']] = item

        total = len(all_legs)
        total_start = time.time()
        print(f"One-way scrape: {total} legs to process (cheapest + best each)")
        print(f"Output: {outfile}")
        sys.stdout.flush()

        with sync_playwright() as p:
            browser = p.chromium.launch(
                headless=True,
                args=['--disable-blink-features=AutomationControlled', '--no-sandbox']
            )

            for i, leg in enumerate(all_legs):
                progress_bar(i, total, f"{leg['id']}  {leg['route']}  {leg['date']}")
                leg_start = time.time()

                result = scrape_oneway_leg(leg, browser)
                existing[result['id']] = result

                elapsed_leg = time.time() - leg_start
                elapsed_total = time.time() - total_start
                remaining_est = (elapsed_total / (i + 1)) * (total - i - 1)
                print(f"  Leg took {elapsed_leg:.0f}s | Total elapsed {elapsed_total:.0f}s | ~{remaining_est:.0f}s remaining")

                with open(outfile, 'w') as f:
                    json.dump(list(existing.values()), f, indent=2)
                print(f"  Saved ({len(existing)}/{total} legs in file)")
                sys.stdout.flush()

                if i < total - 1:
                    pause = random.uniform(10, 20)
                    print(f"  Cooling off {pause:.0f}s...")
                    time.sleep(pause)

            browser.close()

        progress_bar(total, total, "COMPLETE")
        total_elapsed = time.time() - total_start
        print(f"\nDone! {len(existing)} one-way legs saved to {outfile}")
        print(f"Total time: {total_elapsed:.1f}s ({total_elapsed/60:.1f} min)")

    else:
        url = argv[1]
        total_start = time.time()

        with sync_playwright() as p:
            browser = p.chromium.launch(
                headless=True,
                args=['--disable-blink-features=AutomationControlled', '--no-sandbox']
            )
            context = browser.new_context(
                viewport=random.choice(VIEWPORTS),
                user_agent=random.choice(USER_AGENTS),
                locale='en-US',
                timezone_id='America/Los_Angeles',
            )
            page = context.new_page()
            page.add_init_script(STEALTH_INIT_SCRIPT)

            flights = scrape_url(page, url)

            browser.close()

        elapsed = time.time() - total_start
        output = {
            "url": url,
            "elapsed_seconds": round(elapsed, 2),
            "flights_found": len(flights),
            "flights": flights
        }
        print(json.dumps(output, indent=2))


if __name__ == "__main__":
    main()
