"""
Flight analysis pipeline.
Loads multi-city and one-way scraped data, combines them, runs Pareto filtering,
and outputs analysis.json for the HTML dashboard.

Usage:
  python analyze_flights.py                        # analyze today's run (or root fallback)
  python analyze_flights.py --run-id 2026-05-10    # analyze a specific run
"""
import json
import os
import sys
import time
from datetime import date, datetime
from itertools import product as cartesian_product

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
MAX_PRICE = 2000

PERM_TO_LEGS = {
    1: ["leg1_sfo_rom", "leg2_rom_ist", "leg3_ist_ber", "leg4_ber_sfo"],
    2: ["leg1_sfo_rom", "leg2_rom_ber", "leg3_ber_ist", "leg4_ist_sfo"],
    3: ["leg1_sfo_ist", "leg2_ist_rom", "leg3_rom_ber", "leg4_ber_sfo"],
    4: ["leg1_sfo_ist", "leg2_ist_ber", "leg3_ber_rom", "leg4_rom_sfo"],
    5: ["leg1_sfo_ber", "leg2_ber_rom", "leg3_rom_ist", "leg4_ist_sfo"],
    6: ["leg1_sfo_ber", "leg2_ber_ist", "leg3_ist_rom", "leg4_rom_sfo"],
}

PERM_ROUTES = {
    1: "SFO → ROM → IST → BER → SFO",
    2: "SFO → ROM → BER → IST → SFO",
    3: "SFO → IST → ROM → BER → SFO",
    4: "SFO → IST → BER → ROM → SFO",
    5: "SFO → BER → ROM → IST → SFO",
    6: "SFO → BER → IST → ROM → SFO",
}

PERM_SLUGS = {
    1: "sfo-rom-ist-ber-sfo",
    2: "sfo-rom-ber-ist-sfo",
    3: "sfo-ist-rom-ber-sfo",
    4: "sfo-ist-ber-rom-sfo",
    5: "sfo-ber-rom-ist-sfo",
    6: "sfo-ber-ist-rom-sfo",
}


def multicity_filename(perm_id):
    slug = PERM_SLUGS.get(perm_id, f"perm{perm_id}")
    return f"multicity-perm{perm_id}-{slug}.json"


def resolve_file(run_dir, new_name, old_name):
    """Try new-style filename in run_dir, fall back to old-style in SCRIPT_DIR."""
    path = os.path.join(run_dir, new_name)
    if os.path.exists(path):
        return path
    fallback = os.path.join(SCRIPT_DIR, old_name)
    if os.path.exists(fallback):
        return fallback
    return None


def flight_fingerprint(flight):
    """Create a dedup key from leg details."""
    parts = []
    for leg in flight.get("legs", []):
        parts.append(f"{leg.get('airline','')}-{leg.get('depart','')}-{leg.get('arrive','')}-{leg.get('from','')}-{leg.get('to','')}")
    return "|".join(parts)


def pareto_filter(items, price_key="price", time_key="total_transit_min"):
    """Return only Pareto-optimal items (not dominated on price AND time)."""
    result = []
    sorted_items = sorted(items, key=lambda x: x[price_key])
    best_time = float('inf')
    for item in sorted_items:
        if item[time_key] < best_time:
            best_time = item[time_key]
            result.append(item)
    return result


def load_multi_city(run_dir):
    """Load and deduplicate multi-city scraped data."""
    all_flights = []
    for perm_id in range(1, 7):
        path = resolve_file(
            run_dir,
            multicity_filename(perm_id),
            f"scraped-perm{perm_id}-playwright.json",
        )
        if not path:
            print(f"  Warning: no file found for perm {perm_id}, skipping")
            continue
        with open(path) as f:
            data = json.load(f)

        seen = set()
        for sort_key in ["cheapest", "best"]:
            if sort_key not in data:
                continue
            for flight in data[sort_key]["flights"]:
                if not flight.get("price") or not flight.get("total_transit_min"):
                    continue
                fp = flight_fingerprint(flight)
                dedup_key = f"{perm_id}-{fp}-{flight['price']}"
                if dedup_key in seen:
                    continue
                seen.add(dedup_key)
                all_flights.append({
                    "type": "multi_city",
                    "permutation": perm_id,
                    "route": PERM_ROUTES[perm_id],
                    "price": flight["price"],
                    "total_transit_min": flight["total_transit_min"],
                    "legs": flight.get("legs", []),
                    "fare_type": flight.get("fare_type"),
                    "is_self_transfer": flight.get("is_self_transfer", False),
                    "sort_source": sort_key,
                })
    return all_flights


def load_oneway_legs(run_dir):
    """Load one-way leg data, deduplicate per leg, return dict keyed by leg_id."""
    path = resolve_file(run_dir, "oneway-legs.json", "scraped-oneway-playwright.json")
    if not path:
        print("  Warning: no one-way legs file found")
        return {}
    with open(path) as f:
        raw_legs = json.load(f)

    legs = {}
    for leg_data in raw_legs:
        leg_id = leg_data["id"]
        seen = set()
        flights = []
        for sort_key in ["cheapest", "best"]:
            if sort_key not in leg_data:
                continue
            for flight in leg_data[sort_key]["flights"]:
                if not flight.get("price") or not flight.get("total_transit_min"):
                    continue
                fp = flight_fingerprint(flight)
                dedup_key = f"{fp}-{flight['price']}"
                if dedup_key in seen:
                    continue
                seen.add(dedup_key)
                flights.append(flight)
        legs[leg_id] = {
            "route": leg_data["route"],
            "date": leg_data["date"],
            "flights": flights,
        }
    return legs


def build_oneway_combos(legs_data):
    """For each permutation, combine Pareto-optimal legs into full itineraries."""
    all_combos = []
    for perm_id, leg_ids in PERM_TO_LEGS.items():
        leg_options = []
        for lid in leg_ids:
            if lid not in legs_data:
                print(f"  Warning: leg {lid} not found")
                leg_options.append([])
                continue
            flights = legs_data[lid]["flights"]
            pareto = pareto_filter(flights)
            leg_options.append(pareto)

        counts = [len(opts) for opts in leg_options]
        total_combos = 1
        for c in counts:
            total_combos *= c
        print(f"  Perm {perm_id}: legs have {counts} Pareto options = {total_combos:,} combos")

        for combo in cartesian_product(*leg_options):
            total_price = sum(f["price"] for f in combo)
            total_time = sum(f["total_transit_min"] for f in combo)
            if total_price > MAX_PRICE:
                continue

            combined_legs = []
            for idx, f in enumerate(combo):
                leg_copy = {}
                for leg in f.get("legs", []):
                    leg_copy = dict(leg)
                    break
                leg_copy["leg"] = idx + 1
                leg_copy["price"] = f["price"]
                leg_copy["total_transit_min"] = f["total_transit_min"]
                if f.get("fare_type"):
                    leg_copy["fare_type"] = f["fare_type"]
                leg_copy["airline"] = f.get("legs", [{}])[0].get("airline", "Unknown")
                leg_copy["depart"] = f.get("legs", [{}])[0].get("depart", "")
                leg_copy["arrive"] = f.get("legs", [{}])[0].get("arrive", "")
                leg_copy["stops"] = f.get("legs", [{}])[0].get("stops", 0)
                leg_copy["duration_min"] = f.get("legs", [{}])[0].get("duration_min", f["total_transit_min"])
                leg_copy["from"] = f.get("legs", [{}])[0].get("from", "")
                leg_copy["to"] = f.get("legs", [{}])[0].get("to", "")
                leg_copy["leg_id"] = PERM_TO_LEGS[perm_id][idx]
                combined_legs.append(leg_copy)

            all_combos.append({
                "type": "one_way",
                "permutation": perm_id,
                "route": PERM_ROUTES[perm_id],
                "price": total_price,
                "total_transit_min": total_time,
                "legs": combined_legs,
                "is_self_transfer": False,
            })

    return all_combos


def compute_scores(flights):
    """Add analysis scores to each flight."""
    if not flights:
        return flights

    prices = [f["price"] for f in flights]
    times = [f["total_transit_min"] for f in flights]
    min_price, max_price = min(prices), max(prices)
    min_time, max_time = min(times), max(times)
    price_range = max_price - min_price or 1
    time_range = max_time - min_time or 1

    mean_price = sum(prices) / len(prices)
    mean_time = sum(times) / len(times)
    std_price = (sum((p - mean_price)**2 for p in prices) / len(prices)) ** 0.5 or 1
    std_time = (sum((t - mean_time)**2 for t in times) / len(times)) ** 0.5 or 1

    cheapest_price = min_price
    cheapest_flight = min(flights, key=lambda f: f["price"])
    cheapest_time = cheapest_flight["total_transit_min"]

    sorted_prices = sorted(prices)
    sorted_times = sorted(times)

    for f in flights:
        norm_price = (f["price"] - min_price) / price_range
        norm_time = (f["total_transit_min"] - min_time) / time_range

        f["weighted_score_50"] = round(0.5 * norm_price + 0.5 * norm_time, 4)
        f["weighted_score_60"] = round(0.6 * norm_price + 0.4 * norm_time, 4)
        f["weighted_score_70"] = round(0.7 * norm_price + 0.3 * norm_time, 4)

        z_price = (f["price"] - mean_price) / std_price
        z_time = (f["total_transit_min"] - mean_time) / std_time
        f["z_score"] = round(z_price + z_time, 4)

        time_saved = f["total_transit_min"] - min_time
        price_extra = f["price"] - cheapest_price
        if time_saved > 0 and price_extra >= 0:
            f["cost_per_hour_saved"] = round(price_extra / (time_saved / 60), 2)
        elif f["price"] == cheapest_price:
            f["cost_per_hour_saved"] = 0
        else:
            f["cost_per_hour_saved"] = None

        price_rank = sum(1 for p in sorted_prices if p <= f["price"])
        time_rank = sum(1 for t in sorted_times if t <= f["total_transit_min"])
        f["price_percentile"] = round(price_rank / len(flights) * 100, 1)
        f["time_percentile"] = round(time_rank / len(flights) * 100, 1)

        if f["price_percentile"] <= 25 and f["time_percentile"] <= 25:
            f["quadrant"] = "cheap_fast"
        elif f["price_percentile"] <= 25:
            f["quadrant"] = "cheap_slow"
        elif f["time_percentile"] <= 25:
            f["quadrant"] = "expensive_fast"
        else:
            f["quadrant"] = "expensive_slow"

    return flights


def parse_run_id():
    """Parse --run-id from sys.argv, default to today."""
    run_id = date.today().isoformat()
    for i, arg in enumerate(sys.argv):
        if arg == "--run-id" and i + 1 < len(sys.argv):
            run_id = sys.argv[i + 1]
    return run_id


def main():
    run_id = parse_run_id()
    run_dir = os.path.join(SCRIPT_DIR, "data", run_id)
    os.makedirs(run_dir, exist_ok=True)

    start = time.time()
    print("=" * 60)
    print(f"Flight Analysis Pipeline  (run: {run_id})")
    print("=" * 60)

    print("\n[1/5] Loading multi-city data...")
    mc_flights = load_multi_city(run_dir)
    print(f"  Loaded {len(mc_flights)} unique multi-city flights")

    print("\n[2/5] Loading one-way leg data...")
    legs_data = load_oneway_legs(run_dir)
    for lid, ld in legs_data.items():
        print(f"  {lid}: {len(ld['flights'])} unique flights")

    print("\n[3/5] Building one-way combinations...")
    ow_combos = build_oneway_combos(legs_data)
    print(f"  Built {len(ow_combos)} one-way itineraries (under ${MAX_PRICE})")

    print("\n[4/5] Running Pareto filter + analysis...")
    all_flights = mc_flights + ow_combos

    # Assign IDs
    for i, f in enumerate(all_flights):
        f["id"] = f"{f['type'][:2]}-{f['permutation']}-{i}"

    # Pareto filter the full set
    pareto_set = pareto_filter(all_flights)
    pareto_ids = {f["id"] for f in pareto_set}
    for f in all_flights:
        f["pareto"] = f["id"] in pareto_ids

    # Also compute per-permutation Pareto
    for perm_id in range(1, 7):
        perm_flights = [f for f in all_flights if f["permutation"] == perm_id]
        perm_pareto = pareto_filter(perm_flights)
        perm_pareto_ids = {f["id"] for f in perm_pareto}
        for f in all_flights:
            if f["permutation"] == perm_id:
                f["pareto_in_perm"] = f["id"] in perm_pareto_ids

    compute_scores(all_flights)
    print(f"  {len(all_flights)} total flights scored")
    print(f"  {sum(1 for f in all_flights if f['pareto'])} globally Pareto-optimal")
    print(f"  {sum(1 for f in all_flights if f.get('price', 9999) <= 1400)} under $1,400")

    print("\n[5/5] Building output...")

    def flight_brief(f):
        """Compact summary of a flight for the overview."""
        airlines = " → ".join(l.get("airline", "?") for l in f.get("legs", []))
        return {
            "id": f["id"], "type": f["type"], "price": f["price"],
            "total_transit_min": f["total_transit_min"],
            "airlines": airlines, "route": f["route"],
        }

    perm_summary = []
    for perm_id in range(1, 7):
        mc = [f for f in all_flights if f["permutation"] == perm_id and f["type"] == "multi_city"]
        ow = [f for f in all_flights if f["permutation"] == perm_id and f["type"] == "one_way"]
        all_perm = mc + ow

        mc_cheapest = min(mc, key=lambda f: f["price"]) if mc else None
        mc_fastest = min(mc, key=lambda f: f["total_transit_min"]) if mc else None
        ow_cheapest = min(ow, key=lambda f: f["price"]) if ow else None
        ow_fastest = min(ow, key=lambda f: f["total_transit_min"]) if ow else None
        overall_cheapest = min(all_perm, key=lambda f: f["price"]) if all_perm else None
        overall_fastest = min(all_perm, key=lambda f: f["total_transit_min"]) if all_perm else None

        perm_summary.append({
            "id": perm_id,
            "route": PERM_ROUTES[perm_id],
            "multi_city_count": len(mc),
            "oneway_count": len(ow),
            "mc_cheapest": flight_brief(mc_cheapest) if mc_cheapest else None,
            "mc_fastest": flight_brief(mc_fastest) if mc_fastest else None,
            "ow_cheapest": flight_brief(ow_cheapest) if ow_cheapest else None,
            "ow_fastest": flight_brief(ow_fastest) if ow_fastest else None,
            "overall_cheapest": flight_brief(overall_cheapest) if overall_cheapest else None,
            "overall_fastest": flight_brief(overall_fastest) if overall_fastest else None,
        })

    # Global bests
    global_cheapest = min(all_flights, key=lambda f: f["price"])
    global_fastest = min(all_flights, key=lambda f: f["total_transit_min"])
    global_best_value = min(all_flights, key=lambda f: f["weighted_score_50"])
    global_mc_cheapest = min((f for f in all_flights if f["type"] == "multi_city"), key=lambda f: f["price"])
    global_mc_fastest = min((f for f in all_flights if f["type"] == "multi_city"), key=lambda f: f["total_transit_min"])
    global_ow_cheapest = min((f for f in all_flights if f["type"] == "one_way"), key=lambda f: f["price"])
    global_ow_fastest = min((f for f in all_flights if f["type"] == "one_way"), key=lambda f: f["total_transit_min"])

    # Top lists
    under_1400 = [f for f in all_flights if f["price"] <= 1400]
    top_weighted = sorted(all_flights, key=lambda f: f["weighted_score_50"])[:20]
    top_cost_hr = sorted(
        [f for f in all_flights if f.get("cost_per_hour_saved") is not None and f["cost_per_hour_saved"] >= 0],
        key=lambda f: f["cost_per_hour_saved"]
    )[:20]

    output = {
        "generated_at": datetime.now().isoformat(),
        "summary": {
            "total_flights": len(all_flights),
            "multi_city_count": sum(1 for f in all_flights if f["type"] == "multi_city"),
            "oneway_count": sum(1 for f in all_flights if f["type"] == "one_way"),
            "pareto_optimal": sum(1 for f in all_flights if f["pareto"]),
            "under_1400": len(under_1400),
            "price_range": [min(f["price"] for f in all_flights), max(f["price"] for f in all_flights)],
            "time_range_hours": [
                round(min(f["total_transit_min"] for f in all_flights) / 60, 1),
                round(max(f["total_transit_min"] for f in all_flights) / 60, 1),
            ],
        },
        "global_bests": {
            "cheapest": flight_brief(global_cheapest),
            "fastest": flight_brief(global_fastest),
            "best_value": flight_brief(global_best_value),
            "mc_cheapest": flight_brief(global_mc_cheapest),
            "mc_fastest": flight_brief(global_mc_fastest),
            "ow_cheapest": flight_brief(global_ow_cheapest),
            "ow_fastest": flight_brief(global_ow_fastest),
        },
        "permutation_summary": perm_summary,
        "flights": all_flights,
        "top_weighted_50": [f["id"] for f in top_weighted],
        "top_cost_per_hour": [f["id"] for f in top_cost_hr],
    }

    # Write analysis.json to run directory
    outpath = os.path.join(run_dir, "analysis.json")
    with open(outpath, "w") as f:
        json.dump(output, f, indent=1)
    size_mb = os.path.getsize(outpath) / 1024 / 1024

    # Also write to root for backward compat
    root_path = os.path.join(SCRIPT_DIR, "analysis.json")
    with open(root_path, "w") as f:
        json.dump(output, f, indent=1)

    # Write pareto_snapshot.json (slim file for the "over time" tab)
    pareto_flights = [fl for fl in all_flights if fl.get("pareto")]
    snapshot = []
    for fl in pareto_flights:
        airlines = " -> ".join(l.get("airline", "?") for l in fl.get("legs", []))
        snapshot.append({
            "id": fl["id"],
            "price": fl["price"],
            "total_transit_min": fl["total_transit_min"],
            "route": fl["route"],
            "type": fl["type"],
            "permutation": fl["permutation"],
            "airlines": airlines,
        })
    snap_path = os.path.join(run_dir, "pareto_snapshot.json")
    with open(snap_path, "w") as f:
        json.dump(snapshot, f, indent=1)

    # Update data/index.json
    prices_pareto = [fl["price"] for fl in pareto_flights]
    times_pareto = [fl["total_transit_min"] for fl in pareto_flights]
    run_entry = {
        "id": run_id,
        "date": datetime.now().isoformat(),
        "pareto_summary": {
            "count": len(pareto_flights),
            "cheapest_price": min(prices_pareto) if prices_pareto else None,
            "fastest_time_min": min(times_pareto) if times_pareto else None,
            "price_range": [min(prices_pareto), max(prices_pareto)] if prices_pareto else [],
        },
    }
    index_path = os.path.join(SCRIPT_DIR, "data", "index.json")
    if os.path.exists(index_path):
        with open(index_path) as f:
            index_data = json.load(f)
    else:
        index_data = {"runs": []}
    # Replace existing entry for this run_id or append
    index_data["runs"] = [r for r in index_data["runs"] if r["id"] != run_id]
    index_data["runs"].append(run_entry)
    index_data["runs"].sort(key=lambda r: r["id"])
    with open(index_path, "w") as f:
        json.dump(index_data, f, indent=2)

    elapsed = time.time() - start
    print(f"\n{'=' * 60}")
    print(f"Done in {elapsed:.1f}s")
    print(f"Output: {outpath} ({size_mb:.1f} MB)")
    print(f"Pareto snapshot: {snap_path} ({len(snapshot)} flights)")
    print(f"Index updated: {index_path}")
    print(f"Total flights: {len(all_flights)}")
    print(f"Pareto-optimal: {sum(1 for f in all_flights if f['pareto'])}")
    print(f"Under $1,400: {len(under_1400)}")
    print(f"{'=' * 60}")


if __name__ == "__main__":
    main()
