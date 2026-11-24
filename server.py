"""
WattWise server: receives sensor readings, stores them in a database,
predicts expected power with the trained model, and serves the dashboard.

Run:   python server.py
Open:  http://localhost:8000

Needs wattwise_model.joblib (made by train_model.py) in the same folder.
Only standard Python plus pandas / scikit-learn / joblib are used.
"""
import json
import sqlite3
from datetime import datetime
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import joblib
import pandas as pd

BASE = Path(__file__).parent
DB_FILE = BASE / "wattwise.db"
MODEL_FILE = BASE / "wattwise_model.joblib"
PORT = 8000

# ---------------------------------------------------------------- model
if not MODEL_FILE.exists():
    raise SystemExit("wattwise_model.joblib not found. Run: python train_model.py new_energy_data.csv")
bundle = joblib.load(MODEL_FILE)
MODEL, FEATS, MARGIN = bundle["model_a"], bundle["feats_a"], bundle["margin"]


def predict(rows):
    """Expected power (kW) for each reading, using Model A (knows occupancy)."""
    df = pd.DataFrame(rows)
    ts = pd.to_datetime(df["timestamp"])
    df["hour"] = ts.dt.hour
    df["dow"] = ts.dt.day_of_week
    df["is_weekend"] = (df["dow"] >= 5).astype(int)
    df["occ_ratio"] = df["occupancy"] / df["capacity"]
    for col in FEATS:                      # room columns look like "room_Lecture Hall A"
        if col.startswith("room_"):
            df[col] = (df["room_id"] == col[5:]).astype(int)
    return MODEL.predict(df[FEATS])


def is_abnormal(power, expected):
    return power > expected * (1 + MARGIN) + 0.3     # same rule as train_model.py


# ---------------------------------------------------------------- database
def connect():
    conn = sqlite3.connect(DB_FILE)
    conn.row_factory = sqlite3.Row
    return conn


with connect() as c:
    c.execute("""CREATE TABLE IF NOT EXISTS readings (
        timestamp TEXT NOT NULL, room_id TEXT NOT NULL, room_type TEXT, capacity INTEGER,
        occupancy INTEGER, temperature_c REAL, power_kw REAL,
        predicted_kw REAL, flagged INTEGER, received_at TEXT,
        PRIMARY KEY (timestamp, room_id))""")

HOUR = "CAST(substr(timestamp, 12, 2) AS INTEGER)"


def save_readings(rows):
    preds = predict(rows)
    out = []
    with connect() as c:
        for r, p in zip(rows, preds):
            ts = pd.to_datetime(r["timestamp"]).strftime("%Y-%m-%d %H:%M:%S")
            flag = int(is_abnormal(float(r["power_kw"]), p))
            c.execute("INSERT OR REPLACE INTO readings VALUES (?,?,?,?,?,?,?,?,?,?)",
                      (ts, r["room_id"], r.get("room_type"), int(r["capacity"]), int(r["occupancy"]),
                       float(r["temperature_c"]), float(r["power_kw"]), round(float(p), 3), flag,
                       datetime.now().isoformat(timespec="seconds")))
            out.append({"room_id": r["room_id"], "timestamp": ts, "predicted_kw": round(float(p), 3), "flagged": bool(flag)})
    return out


def dashboard_payload(day=None, hour=None):
    """Data for the dashboard, in the same shape as today_data.js."""
    with connect() as c:
        if day is None:
            last = c.execute("SELECT MAX(timestamp) FROM readings").fetchone()[0]
            if last is None:
                return {"rooms": []}
            day = last[:10]
        now = hour if hour is not None else c.execute(
            f"SELECT MAX({HOUR}) FROM readings WHERE substr(timestamp,1,10)=?", (day,)).fetchone()[0]
        if now is None:
            return {"rooms": []}
        rooms = []
        for room in [r[0] for r in c.execute(
                "SELECT DISTINCT room_id FROM readings WHERE substr(timestamp,1,10)=? ORDER BY room_id", (day,))]:
            rows = {r["h"]: r for r in c.execute(
                f"SELECT {HOUR} AS h, * FROM readings WHERE room_id=? AND substr(timestamp,1,10)=? AND {HOUR}<=?",
                (room, day, now))}
            if not rows:
                continue
            cur = rows[max(rows)]
            pred_hourly = []
            for h in range(24):
                if h in rows:
                    pred_hourly.append(rows[h]["predicted_kw"])
                else:   # hour not received yet: typical prediction for this room and hour on earlier days
                    typ = c.execute(f"SELECT AVG(predicted_kw) FROM readings WHERE room_id=? AND {HOUR}=?", (room, h)).fetchone()[0]
                    pred_hourly.append(round(typ, 3) if typ is not None else 0)
            actual_hourly = [rows[h]["power_kw"] if h in rows else 0 for h in range(now + 1)]
            rooms.append({"room_name": room, "room_type": cur["room_type"], "occupancy": cur["occupancy"],
                          "capacity": cur["capacity"], "power_kw": cur["power_kw"], "predicted_kw": cur["predicted_kw"],
                          "flagged": bool(cur["flagged"]), "predicted_hourly": pred_hourly, "actual_hourly": actual_hourly})
    as_of = datetime.strptime(day, "%Y-%m-%d").strftime("%d %b %Y") + f", {now:02d}:00"
    return {"asOf": as_of, "nowHour": now, "reductionPct": None, "rooms": rooms}


# ---------------------------------------------------------------- web server
class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *a, **k):
        super().__init__(*a, directory=str(BASE), **k)

    def log_message(self, *args):          # keep the terminal quiet
        pass

    def send_json(self, data, status=200):
        body = json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Access-Control-Allow-Origin", "*")     # lets the dashboard load from any origin
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        u = urlparse(self.path)
        q = parse_qs(u.query)
        if u.path == "/api/dashboard":
            day = q.get("day", [None])[0]
            hour = int(q["hour"][0]) if "hour" in q else None
            return self.send_json(dashboard_payload(day, hour))
        if u.path == "/api/readings":                 # latest stored readings, handy for checking the database
            n = int(q.get("limit", ["20"])[0])
            with connect() as c:
                rows = [dict(r) for r in c.execute("SELECT * FROM readings ORDER BY timestamp DESC, room_id LIMIT ?", (n,))]
            return self.send_json(rows)
        if u.path == "/api/status":
            with connect() as c:
                n, first, last = c.execute("SELECT COUNT(*), MIN(timestamp), MAX(timestamp) FROM readings").fetchone()
            return self.send_json({"readings": n, "first": first, "last": last})
        return super().do_GET()                       # otherwise serve dashboard files

    def do_POST(self):
        if urlparse(self.path).path != "/api/readings":
            return self.send_json({"error": "not found"}, 404)
        try:
            data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            rows = data if isinstance(data, list) else [data]
            need = {"timestamp", "room_id", "capacity", "occupancy", "temperature_c", "power_kw"}
            for r in rows:
                missing = need - set(r)
                if missing:
                    return self.send_json({"error": f"missing fields: {sorted(missing)}"}, 400)
            self.send_json({"saved": len(rows), "results": save_readings(rows)})
        except Exception as e:
            self.send_json({"error": str(e)}, 400)


if __name__ == "__main__":
    print("WattWise server running.")
    print(f"  Dashboard: http://localhost:{PORT}")
    print(f"  Database : {DB_FILE.name}   (press Ctrl+C to stop)")
    ThreadingHTTPServer(("", PORT), Handler).serve_forever()
