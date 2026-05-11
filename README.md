# Flight Pareto Optimizer

Find the best flight deals for multi-city trips by scraping Kayak, analyzing thousands of combinations, and filtering them down to the Pareto-optimal frontier — the flights where no other option is both cheaper AND faster.

## What It Does

Planning a multi-city Europe trip means choosing between 6 route permutations, each with dozens of flight options per leg. Booking as a single multi-city itinerary vs. combining individual one-way tickets can yield very different prices. This tool automates the entire search:

1. **Scrapes Kayak** using Playwright (headless Chromium) with anti-detection stealth
2. **Combines flights** — both multi-city bookings and one-way combinations across all permutations
3. **Runs Pareto analysis** to find the rational frontier of price vs. travel time
4. **Tracks prices over time** so you can see how the Pareto front shifts day-to-day
5. **Renders an interactive dashboard** with scatter plots, cost-per-hour analysis, and side-by-side comparison

## By the Numbers

From a single run scraping a 3-city trip (SFO → Rome, Istanbul, Berlin → SFO):

| Metric | Value |
|--------|-------|
| Route permutations | 6 |
| One-way legs scraped | 18 |
| Raw flights scraped | ~2,300 multi-city + ~7,400 one-way legs |
| Unique itineraries analyzed | **4,698** |
| Pareto-optimal flights | **19** |
| Price range | $1,021 – $6,936 |
| Travel time range | 30h – 101h |

Out of nearly 5,000 possible itineraries, only **19 flights** land on the Pareto front — these are the only rational choices where you're making a real trade-off between money and time. Every other flight is beaten on both dimensions by at least one Pareto-optimal option.

## The Dashboard

The HTML dashboard (`flights.html`) provides four analysis views:

- **Overview** — cheapest and fastest options per route at a glance
- **Best Trade-offs** — interactive scatter plot with the Pareto front highlighted
- **What Does Speed Cost?** — how many $/hr you pay for faster flights vs. the cheapest option
- **Compare** — side-by-side comparison of up to 4 flights with full leg details
- **Pareto Over Time** — overlay chart showing how the frontier shifts across scrape dates

## How to Run

### Prerequisites

```bash
python -m venv .venv && source .venv/bin/activate
pip install playwright
playwright install chromium
```

### Step 1: Scrape Kayak

```bash
python scrape_kayak.py --all --run-id $(date +%Y-%m-%d)
python scrape_kayak.py --oneway --run-id $(date +%Y-%m-%d)
```

Scrapes all 6 multi-city permutations and 18 one-way legs. Output goes to `data/YYYY-MM-DD/` with descriptive filenames like `multicity-perm1-sfo-rom-ist-ber-sfo.json`.

### Step 2: Analyze

```bash
python analyze_flights.py --run-id $(date +%Y-%m-%d)
```

Generates `analysis.json` (full scored dataset), `pareto_snapshot.json` (slim Pareto front for history tracking), and updates `data/index.json`.

### Step 3: View

```bash
python -m http.server 8000
```

Open [http://localhost:8000/flights.html](http://localhost:8000/flights.html). Select the run date from the dropdown. Use the "Pareto Over Time" tab to watch prices evolve.

`--run-id` defaults to today's date if omitted. Always use **today's date** — it represents when prices were scraped.

## Project Structure

```
├── scrape_kayak.py          # Playwright-based Kayak scraper
├── analyze_flights.py       # Pareto analysis + scoring pipeline
├── flights.html             # Interactive dashboard (vanilla JS, no deps)
├── kayak-flights.json       # Trip config: URLs for all permutations & legs
├── data/
│   ├── index.json           # Manifest of all runs
│   └── YYYY-MM-DD/          # Per-run archived data
│       ├── multicity-perm*   # Multi-city scrape results
│       ├── oneway-legs.json  # One-way leg scrape results
│       ├── analysis.json     # Full analysis output
│       └── pareto_snapshot.json  # Slim Pareto front for history
└── europe-trip-flight-comparison.md  # Manual Google Flights comparison notes
```

## How It Works

**Scraping**: Playwright launches headless Chromium with stealth patches (spoofed webdriver, plugins, user agent rotation, random viewports, human-like delays and scrolling). Each flight card is parsed from Kayak's DOM into structured JSON with price, airlines, stops, duration, and airport codes.

**One-way combinations**: For each of the 6 route permutations, the 4 individual legs are Pareto-filtered independently, then combined via Cartesian product. Only combinations under the price cap ($2,000) are kept.

**Pareto filtering**: A flight is Pareto-optimal if no other flight dominates it on both price AND travel time. The algorithm sorts by price ascending and tracks the running minimum time — any flight that improves the best-seen time is on the frontier.

**Scoring**: Each flight gets normalized scores (weighted price/time), z-scores, percentile ranks, quadrant classification (cheap-fast, cheap-slow, etc.), and a cost-per-hour-saved metric relative to the cheapest option.
