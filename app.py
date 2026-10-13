"""
ZKTeco Attendance System — Flask Web Backend
Ephemeral connections: connect → use → disconnect immediately.
Features: aliases, auto-sync, live dashboard, per-employee summary.
"""
import os, json, sqlite3, datetime, io, threading, time as _time
from flask import Flask, jsonify, request, send_file, render_template
import pandas as pd
from attendance_system import ZKTecoAttendance

app = Flask(__name__)

DEVICES_FILE = os.environ.get("DEVICES_FILE", "devices.json")
DB_FILE      = os.environ.get("DB_FILE",      "/app/data/attendance_cache.db")
ALIASES_FILE = os.environ.get("ALIASES_FILE", "/app/data/aliases.json")
FLASK_PORT   = int(os.environ.get("FLASK_PORT", 5050))

# ── Active device config (no live socket held) ────────────────────────────────
_cfg = {"device": None, "lock": threading.Lock()}

# ── Auto-sync state ───────────────────────────────────────────────────────────
_sync = {
    "enabled":      False,
    "interval_min": 10,
    "last_at":      None,       # ISO string
    "last_status":  "never",
    "busy":         False,
}

# ─────────────────────────────────────────────────────────────────────────────
# Database
# ─────────────────────────────────────────────────────────────────────────────

def get_db():
    c = sqlite3.connect(DB_FILE)
    c.row_factory = sqlite3.Row
    return c

def init_db():
    with get_db() as c:
        c.execute("""
            CREATE TABLE IF NOT EXISTS attendance (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                device_name TEXT NOT NULL,
                user_id     TEXT NOT NULL,
                user_name   TEXT,
                timestamp   TEXT NOT NULL,
                status      TEXT NOT NULL,
                fetched_at  TEXT NOT NULL
            )
        """)
        c.execute("""
            CREATE UNIQUE INDEX IF NOT EXISTS uq_punch
            ON attendance (device_name, user_id, timestamp, status)
        """)
        c.commit()

def store_in_cache(df, device_name):
    fetched_at = datetime.datetime.now().isoformat()
    with get_db() as c:
        for _, row in df.iterrows():
            ts = row["timestamp"].strftime("%Y-%m-%dT%H:%M:%S")
            c.execute(
                "INSERT OR IGNORE INTO attendance "
                "(device_name, user_id, user_name, timestamp, status, fetched_at) "
                "VALUES (?,?,?,?,?,?)",
                (device_name, str(row["user_id"]), str(row["user_name"]),
                 ts, str(row["status"]), fetched_at),
            )
        c.commit()

def fetch_from_cache(start_date=None, end_date=None, device_name=None):
    q, p = "SELECT * FROM attendance WHERE 1=1", []
    if device_name:
        q += " AND device_name=?"; p.append(device_name)
    if start_date:
        q += " AND timestamp>=?"; p.append(start_date.strftime("%Y-%m-%d"))
    if end_date:
        q += " AND timestamp<=?"; p.append(end_date.strftime("%Y-%m-%dT23:59:59"))
    q += " ORDER BY user_id, timestamp"
    with get_db() as c:
        return [dict(r) for r in c.execute(q, p).fetchall()]

# ─────────────────────────────────────────────────────────────────────────────
# Aliases
# ─────────────────────────────────────────────────────────────────────────────

def load_aliases():
    if not os.path.exists(ALIASES_FILE):
        return {}
    with open(ALIASES_FILE) as f:
        try:    return json.load(f)
        except: return {}

def save_aliases(aliases):
    os.makedirs(os.path.dirname(os.path.abspath(ALIASES_FILE)), exist_ok=True)
    with open(ALIASES_FILE, "w") as f:
        json.dump(aliases, f, indent=2)

def apply_aliases(records):
    """Overwrite user_name with alias; add department field."""
    aliases = load_aliases()
    for rec in records:
        uid = str(rec.get("user_id", ""))
        a   = aliases.get(uid)
        if a:
            rec["user_name"]  = a.get("display_name") or rec.get("user_name", uid)
            rec["department"] = a.get("department", "")
        else:
            rec.setdefault("department", "")
    return records

# ─────────────────────────────────────────────────────────────────────────────
# Devices file
# ─────────────────────────────────────────────────────────────────────────────

def load_devices():
    if not os.path.exists(DEVICES_FILE):
        return []
    with open(DEVICES_FILE) as f:
        try:    return json.load(f)
        except: return []

def save_devices(devs):
    with open(DEVICES_FILE, "w") as f:
        json.dump(devs, f, indent=2)

# ─────────────────────────────────────────────────────────────────────────────
# Utilities
# ─────────────────────────────────────────────────────────────────────────────

def df_to_records(df):
    return [{
        "user_id":     str(r["user_id"]),
        "user_name":   str(r["user_name"]),
        "timestamp":   r["timestamp"].strftime("%Y-%m-%dT%H:%M:%S"),
        "status":      str(r["status"]),
        "device_name": str(r.get("device_name", "")),
    } for _, r in df.iterrows()]

def parse_date(s):
    if not s: return None
    return datetime.datetime.strptime(s, "%Y-%m-%d").date()

def _make_att(dev, timeout=20):
    return ZKTecoAttendance(dev["ip"], port=dev["port"], timeout=timeout)

def _safe_name(s): return s.replace(" ", "_").replace("/", "_")
def _now_str():    return datetime.datetime.now().strftime("%Y%m%d_%H%M%S")

# ─────────────────────────────────────────────────────────────────────────────
# Auto-sync background thread
# ─────────────────────────────────────────────────────────────────────────────

def _do_sync():
    if _sync["busy"]:
        return
    dev = _cfg["device"]
    if not dev:
        _sync["last_status"] = "no device configured"
        return
    _sync["busy"] = True
    try:
        att = _make_att(dev, timeout=60)
        if not att.connect():
            _sync["last_status"] = "connect failed"
            return
        try:
            df = att.get_raw_attendance(None, None, device_name=dev["name"])
            if df is not None and not df.empty:
                store_in_cache(df, dev["name"])
            count = 0 if (df is None or df.empty) else len(df)
            _sync["last_at"]     = datetime.datetime.now().isoformat()
            _sync["last_status"] = f"ok — {count} records synced"
        except Exception as e:
            _sync["last_status"] = f"fetch error: {e}"
        finally:
            att.disconnect()
    except Exception as e:
        _sync["last_status"] = f"error: {e}"
    finally:
        _sync["busy"] = False

def _sync_loop():
    while True:
        _time.sleep(30)   # check every 30 s
        if not _sync["enabled"] or _sync["busy"]:
            continue
        now = datetime.datetime.now()
        if _sync["last_at"]:
            elapsed = (now - datetime.datetime.fromisoformat(_sync["last_at"])).total_seconds()
            if elapsed < _sync["interval_min"] * 60:
                continue
        threading.Thread(target=_do_sync, daemon=True).start()

threading.Thread(target=_sync_loop, daemon=True, name="zk-autosync").start()

# ─────────────────────────────────────────────────────────────────────────────
# Routes — Frontend
# ─────────────────────────────────────────────────────────────────────────────

@app.route("/")
def index():
    return render_template("index.html")

# ─────────────────────────────────────────────────────────────────────────────
# Routes — Devices
# ─────────────────────────────────────────────────────────────────────────────

@app.route("/api/devices", methods=["GET"])
def api_get_devices():
    return jsonify(load_devices())

@app.route("/api/devices", methods=["POST"])
def api_add_device():
    d    = request.json or {}
    name = str(d.get("name","")).strip()
    ip   = str(d.get("ip","")).strip()
    port = int(d.get("port", 4370))
    if not name or not ip:
        return jsonify({"error": "Name and IP are required"}), 400
    devs = load_devices()
    if any(x["name"] == name for x in devs):
        return jsonify({"error": "Device name already exists"}), 400
    devs.append({"name": name, "ip": ip, "port": port})
    save_devices(devs)
    return jsonify({"ok": True})

@app.route("/api/devices/<path:name>", methods=["PUT"])
def api_edit_device(name):
    d    = request.json or {}
    devs = load_devices()
    for dev in devs:
        if dev["name"] == name:
            dev["name"] = str(d.get("name", dev["name"])).strip()
            dev["ip"]   = str(d.get("ip",   dev["ip"])).strip()
            dev["port"] = int(d.get("port",  dev["port"]))
            save_devices(devs)
            return jsonify({"ok": True})
    return jsonify({"error": "Not found"}), 404

@app.route("/api/devices/<path:name>", methods=["DELETE"])
def api_delete_device(name):
    devs = load_devices()
    new  = [x for x in devs if x["name"] != name]
    if len(new) == len(devs):
        return jsonify({"error": "Not found"}), 404
    save_devices(new)
    return jsonify({"ok": True})

# ─────────────────────────────────────────────────────────────────────────────
# Routes — Connection
# ─────────────────────────────────────────────────────────────────────────────

@app.route("/api/connect", methods=["POST"])
def api_connect():
    d    = request.json or {}
    ip   = str(d.get("ip","")).strip()
    port = int(d.get("port", 4370))
    name = str(d.get("name", f"Device_{ip}")).strip() or f"Device_{ip}"
    if not ip:
        return jsonify({"error": "IP address is required"}), 400
    att = _make_att({"ip": ip, "port": port}, timeout=10)
    ok  = att.connect()
    att.disconnect()
    if not ok:
        return jsonify({"error": "Could not reach device. Check IP/port and ensure nothing else is connected to it."}), 500
    device = {"name": name, "ip": ip, "port": port}
    with _cfg["lock"]:
        _cfg["device"] = device
    devs = load_devices()
    if not any(x["ip"] == ip and x["port"] == port for x in devs):
        devs.append(device); save_devices(devs)
    return jsonify({"ok": True, "device": device})

@app.route("/api/disconnect", methods=["POST"])
def api_disconnect():
    with _cfg["lock"]:
        _cfg["device"] = None
    return jsonify({"ok": True})

@app.route("/api/status", methods=["GET"])
def api_status():
    dev = _cfg["device"]
    return jsonify({"connected": dev is not None, "device": dev})

# ─────────────────────────────────────────────────────────────────────────────
# Routes — Aliases
# ─────────────────────────────────────────────────────────────────────────────

@app.route("/api/aliases", methods=["GET"])
def api_get_aliases():
    return jsonify(load_aliases())

@app.route("/api/aliases/import", methods=["POST"])
def api_import_aliases():
    dev = _cfg["device"]
    if not dev:
        return jsonify({"error": "No device configured. Connect first."}), 400
    att = _make_att(dev, timeout=20)
    if not att.connect():
        return jsonify({"error": "Could not connect to device"}), 500
    try:
        users   = att.conn.get_users()
        aliases = load_aliases()
        added   = 0
        for u in users:
            uid = str(u.user_id)
            if uid not in aliases:
                aliases[uid] = {
                    "display_name": (u.name or "").strip() or f"User {uid}",
                    "department":   "",
                }
                added += 1
        save_aliases(aliases)
        return jsonify({"ok": True, "added": added, "total": len(aliases)})
    finally:
        att.disconnect()

@app.route("/api/aliases/<user_id>", methods=["PUT"])
def api_set_alias(user_id):
    d       = request.json or {}
    aliases = load_aliases()
    aliases[str(user_id)] = {
        "display_name": str(d.get("display_name", user_id)).strip(),
        "department":   str(d.get("department", "")).strip(),
    }
    save_aliases(aliases)
    return jsonify({"ok": True})

@app.route("/api/aliases/<user_id>", methods=["DELETE"])
def api_delete_alias(user_id):
    aliases = load_aliases()
    aliases.pop(str(user_id), None)
    save_aliases(aliases)
    return jsonify({"ok": True})

# ─────────────────────────────────────────────────────────────────────────────
# Routes — Auto-sync
# ─────────────────────────────────────────────────────────────────────────────

@app.route("/api/sync/status", methods=["GET"])
def api_sync_status():
    return jsonify({
        "enabled":      _sync["enabled"],
        "interval_min": _sync["interval_min"],
        "last_at":      _sync["last_at"],
        "last_status":  _sync["last_status"],
        "busy":         _sync["busy"],
    })

@app.route("/api/sync/config", methods=["POST"])
def api_sync_config():
    d = request.json or {}
    if "enabled"      in d: _sync["enabled"]      = bool(d["enabled"])
    if "interval_min" in d: _sync["interval_min"] = max(1, min(int(d["interval_min"]), 1440))
    return jsonify({"ok": True})

@app.route("/api/sync/trigger", methods=["POST"])
def api_sync_trigger():
    if _sync["busy"]:
        return jsonify({"error": "Sync already in progress"}), 400
    threading.Thread(target=_do_sync, daemon=True).start()
    return jsonify({"ok": True})

# ─────────────────────────────────────────────────────────────────────────────
# Routes — Live dashboard
# ─────────────────────────────────────────────────────────────────────────────

@app.route("/api/live/in-now", methods=["GET"])
def api_in_now():
    today   = datetime.date.today()
    records = apply_aliases(fetch_from_cache(today, today))
    latest  = {}
    for rec in records:
        uid = rec["user_id"]
        if uid not in latest or rec["timestamp"] > latest[uid]["timestamp"]:
            latest[uid] = rec
    in_now = sorted(
        [r for r in latest.values() if r["status"] == "Check In"],
        key=lambda x: x["user_name"],
    )
    return jsonify({"records": in_now, "count": len(in_now),
                    "as_of": datetime.datetime.now().isoformat()})

@app.route("/api/live/absent", methods=["GET"])
def api_absent():
    today   = datetime.date.today()
    records = fetch_from_cache(today, today)
    aliases = load_aliases()
    present = set(str(r["user_id"]) for r in records)
    absent  = sorted(
        [{"user_id": uid,
          "user_name":  info.get("display_name", f"User {uid}"),
          "department": info.get("department", "")}
         for uid, info in aliases.items() if uid not in present],
        key=lambda x: (x["department"], x["user_name"]),
    )
    return jsonify({"records": absent, "count": len(absent)})

# ─────────────────────────────────────────────────────────────────────────────
# Routes — Per-employee summary
# ─────────────────────────────────────────────────────────────────────────────

@app.route("/api/summary", methods=["POST"])
def api_summary():
    from collections import defaultdict
    d     = request.json or {}
    start = parse_date(d.get("start_date"))
    end   = parse_date(d.get("end_date"))
    dev   = _cfg["device"]

    records = apply_aliases(fetch_from_cache(start, end, dev["name"] if dev else None))

    by_user = defaultdict(list)
    for rec in records:
        by_user[rec["user_id"]].append(rec)

    summary = []
    for uid, recs in by_user.items():
        recs.sort(key=lambda x: x["timestamp"])
        name = recs[0]["user_name"]
        dept = recs[0].get("department", "")

        by_day = defaultdict(list)
        for rec in recs:
            by_day[rec["timestamp"][:10]].append(rec)

        total_minutes = 0
        first_punches = []
        for day_recs in by_day.values():
            day_recs.sort(key=lambda x: x["timestamp"])
            ins  = [r for r in day_recs if r["status"] == "Check In"]
            outs = [r for r in day_recs if r["status"] == "Check Out"]
            if ins:
                first_punches.append(ins[0]["timestamp"][11:16])
            if ins and outs:
                try:
                    t_in  = datetime.datetime.fromisoformat(ins[0]["timestamp"])
                    t_out = datetime.datetime.fromisoformat(outs[-1]["timestamp"])
                    if t_out > t_in:
                        total_minutes += int((t_out - t_in).total_seconds() // 60)
                except Exception:
                    pass

        avg_arrival = ""
        if first_punches:
            avg_s = sum(int(t[:2])*3600 + int(t[3:5])*60 for t in first_punches) // len(first_punches)
            avg_arrival = f"{avg_s//3600:02d}:{(avg_s%3600)//60:02d}"

        summary.append({
            "user_id":      uid,
            "user_name":    name,
            "department":   dept,
            "days_present": len(by_day),
            "total_hours":  f"{total_minutes//60}h {total_minutes%60:02d}m",
            "total_min":    total_minutes,
            "avg_arrival":  avg_arrival,
        })

    summary.sort(key=lambda x: (x["department"], x["user_name"]))
    return jsonify({"summary": summary})

# ─────────────────────────────────────────────────────────────────────────────
# Routes — Attendance raw + export
# ─────────────────────────────────────────────────────────────────────────────

@app.route("/api/attendance/raw", methods=["POST"])
def api_raw_attendance():
    d      = request.json or {}
    start  = parse_date(d.get("start_date"))
    end    = parse_date(d.get("end_date"))
    source = d.get("source", "live")
    dev    = _cfg["device"]

    if source == "cache" or dev is None:
        records = apply_aliases(fetch_from_cache(start, end, dev["name"] if dev else None))
        return jsonify({"records": records, "source": "cache"})

    att = _make_att(dev, timeout=60)
    if not att.connect():
        return jsonify({"error": "Could not connect to device. Try again in a few seconds."}), 500
    try:
        df = att.get_raw_attendance(start, end, device_name=dev["name"])
    except Exception as e:
        return jsonify({"error": f"Fetch error: {e}"}), 500
    finally:
        att.disconnect()

    if df is None or df.empty:
        return jsonify({"records": [], "source": "live"})

    store_in_cache(df, dev["name"])
    records = apply_aliases(df_to_records(df))
    return jsonify({"records": records, "source": "live"})

@app.route("/api/attendance/export/csv", methods=["POST"])
def export_csv():
    d = request.json or {}
    records = d.get("records", [])
    if not records: return jsonify({"error": "No records"}), 400
    buf = io.BytesIO(pd.DataFrame(records).to_csv(index=False).encode())
    return send_file(buf, mimetype="text/csv", as_attachment=True,
                     download_name=f"attendance_{_safe_name(d.get('device_name','x'))}_{_now_str()}.csv")

@app.route("/api/attendance/export/excel", methods=["POST"])
def export_excel():
    d = request.json or {}
    records = d.get("records", [])
    if not records: return jsonify({"error": "No records"}), 400
    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as w:
        pd.DataFrame(records).to_excel(w, index=False, sheet_name="Attendance")
    buf.seek(0)
    return send_file(buf,
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        as_attachment=True,
        download_name=f"attendance_{_safe_name(d.get('device_name','x'))}_{_now_str()}.xlsx")

@app.route("/api/attendance/export/pdf", methods=["POST"])
def export_pdf():
    from fpdf import FPDF
    d = request.json or {}
    records = d.get("records", [])
    if not records: return jsonify({"error": "No records"}), 400
    device_name = d.get("device_name", "Unknown")
    pdf = FPDF(); pdf.add_page(); pdf.set_auto_page_break(auto=True, margin=15)
    pdf.set_font("Arial","B",14)
    pdf.cell(0,10,f"Attendance Report — {device_name}",ln=True,align="C")
    pdf.set_font("Arial","",10)
    pdf.cell(0,7,f"Period: {d.get('start_date','')}  to  {d.get('end_date','')}",ln=True,align="C")
    pdf.ln(4)
    hdrs = ["ID","Name","Dept","Date","Time","Status"]
    wids = [18,38,28,25,20,26]
    pdf.set_font("Arial","B",9); pdf.set_fill_color(230,230,230)
    for h,w in zip(hdrs,wids): pdf.cell(w,8,h,border=1,align="C",fill=True)
    pdf.ln(); pdf.set_font("Arial","",8)
    for rec in records:
        ts  = rec.get("timestamp","")
        st  = str(rec.get("status",""))
        pdf.set_fill_color(212,247,212) if st=="Check In" else pdf.set_fill_color(212,230,247)
        vals = [str(rec.get("user_id",""))[:10], str(rec.get("user_name",""))[:20],
                str(rec.get("department",""))[:14], ts[:10], ts[11:19], st[:14]]
        for v,w in zip(vals,wids): pdf.cell(w,7,v,border=1,fill=True)
        pdf.ln()
    buf = io.BytesIO(bytes(pdf.output(dest="S"),encoding="latin-1"))
    return send_file(buf, mimetype="application/pdf", as_attachment=True,
                     download_name=f"attendance_{_safe_name(device_name)}_{_now_str()}.pdf")

# ─────────────────────────────────────────────────────────────────────────────
# Entry point
# ─────────────────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    init_db()
    app.run(host="0.0.0.0", port=FLASK_PORT, debug=False)
