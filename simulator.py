"""
WattWise IoT simulator: behaves like the room sensors.
It replays the readings in the CSV and sends them to the WattWise server.

1. Start the server first:   python server.py
2. Then run this script:     python simulator.py

Options:  --file new_energy_data.csv   --start 2026-11-10   --hours 48   --interval 2
  Readings before --start are sent at once as stored history.
  Readings from --start onward are sent live, one hour of all rooms every --interval seconds.
"""
import argparse
import csv
import json
import time
import urllib.error
import urllib.request
from itertools import groupby
from pathlib import Path

ap = argparse.ArgumentParser()
ap.add_argument("--file", default="new_energy_data.csv")
ap.add_argument("--start", default="2026-11-10", help="date where live streaming begins")
ap.add_argument("--hours", type=int, default=48, help="how many hours to stream live")
ap.add_argument("--interval", type=float, default=2, help="seconds between hours")
ap.add_argument("--url", default="http://localhost:8000/api/readings")
ap.add_argument("--no-history", action="store_true", help="skip sending earlier readings")
a = ap.parse_args()

DATA_FILE = Path(__file__).parent / a.file


def send(rows):
    """What a real sensor node would do: POST its readings as JSON."""
    body = json.dumps(rows).encode()
    req = urllib.request.Request(a.url, data=body, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return json.loads(resp.read())
    except urllib.error.URLError:
        raise SystemExit("Cannot reach the server. Start it first with:  python server.py")


def sensor_message(r):
    """Only what a sensor can really measure (no 'anomaly' label)."""
    return {"timestamp": r["timestamp"], "room_id": r["room_id"], "room_type": r["room_type"],
            "capacity": int(r["capacity"]), "occupancy": int(r["occupancy"]),
            "temperature_c": float(r["temperature_c"]), "power_kw": float(r["power_kw"])}


print("====================================")
print("       WATTWISE IoT SIMULATOR")
print("====================================")
if not DATA_FILE.exists():
    raise SystemExit(f"ERROR: dataset not found: {DATA_FILE.name}")
with open(DATA_FILE, "r", encoding="utf-8") as f:
    readings = sorted(csv.DictReader(f), key=lambda r: (r["timestamp"], r["room_id"]))
print("Dataset loaded successfully! Total readings:", len(readings))

history = [r for r in readings if r["timestamp"][:10] < a.start]
live = [r for r in readings if r["timestamp"][:10] >= a.start]

if history and not a.no_history:
    print(f"\nSending {len(history)} earlier readings as stored history...")
    for i in range(0, len(history), 500):
        send([sensor_message(r) for r in history[i:i + 500]])
    print("History stored.")

print(f"\nStarting live simulation from {a.start} ({a.hours} hours, every {a.interval}s)...\n")
for n, (ts, group) in enumerate(groupby(live, key=lambda r: r["timestamp"]), start=1):
    if n > a.hours:
        break
    group = list(group)
    result = send([sensor_message(r) for r in group])["results"]
    print(f"--- Hour {n}: {ts} ---")
    for r, res in zip(group, result):
        verdict = "ALERT: abnormal" if res["flagged"] else "normal"
        truth = " (simulated event: INJECTED ANOMALY)" if r["is_injected_anomaly"] == "1" else ""
        print(f"  {r['room_id']:<16} occupancy {r['occupancy']:>3}  {r['temperature_c']:>5} C  "
              f"{float(r['power_kw']):>5.2f} kW  expected {res['predicted_kw']:>5.2f} kW  -> {verdict}{truth}")
    time.sleep(a.interval)

print("\n====================================")
print("IoT simulation completed successfully!")
print("====================================")
