from flask import Flask, jsonify, render_template, Response, request, redirect, url_for
import random
import datetime
import sqlite3
import csv
import io
import threading
import time
import re
import os

app = Flask(__name__)

def db():
    return sqlite3.connect("poultry.db", check_same_thread=False)

def init_db():
    conn = db()
    c = conn.cursor()

    c.execute("""
        CREATE TABLE IF NOT EXISTS readings (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            timestamp TEXT,
            temperature REAL,
            humidity REAL,
            ammonia INTEGER,
            light INTEGER
        )
    """)

    c.execute("""
        CREATE TABLE IF NOT EXISTS inventory (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            sku TEXT,
            category TEXT,
            unit TEXT,
            unit_factor REAL DEFAULT 1,
            quantity REAL DEFAULT 0,
            reorder_level REAL DEFAULT 0,
            target_level REAL DEFAULT 0,
            avg_cost REAL DEFAULT 0,
            last_updated TEXT
        )
    """)

    c.execute("""
        CREATE TABLE IF NOT EXISTS transactions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            timestamp TEXT,
            item_id INTEGER,
            type TEXT,
            quantity REAL,
            unit_price REAL,
            total REAL,
            profit REAL,
            party TEXT,
            note TEXT,
            FOREIGN KEY(item_id) REFERENCES inventory(id)
        )
    """)

    c.execute("""
        CREATE TABLE IF NOT EXISTS schedule_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            date TEXT NOT NULL,
            category TEXT NOT NULL,
            title TEXT NOT NULL,
            notes TEXT,
            created_at TEXT NOT NULL
        )
    """)
    conn.commit()
    conn.close()

init_db()

def save_reading(data):
    conn = db()
    c = conn.cursor()
    c.execute("""
        INSERT INTO readings (timestamp, temperature, humidity, ammonia, light)
        VALUES (?, ?, ?, ?, ?)
    """, (data["timestamp"], data["temperature"], data["humidity"], data["ammonia"], data["light"]))
    conn.commit()
    conn.close()

def make_reading():
    # Simulated readings tuned around recommended ranges
    # Temperature ideal 18-22°C (warning 15-18 or 22-25, danger <15 or >25)
    temperature = round(random.uniform(18, 25), 1)
    # Humidity ideal 50-70% (warning 30-50 or 70-80, danger <30 or >80)
    humidity = round(random.uniform(45, 75), 1)
    # Ammonia ideal <10 ppm, warning 10-25, danger >25
    ammonia = max(0, int(random.gauss(12, 6)))  # centered near 12 ppm with some noise
    # Light ideal 20-30 lux daytime (warning 10-20 or 30-50, danger <10 or >50)
    light = max(0, int(random.gauss(28, 10)))

    return {
        "timestamp": datetime.datetime.now().isoformat(),
        "temperature": temperature,
        "humidity": humidity,
        "ammonia": ammonia,
        "light": light
    }

def auto_generate_data():
    while True:
        data = make_reading()
        save_reading(data)
        time.sleep(5)

def mq_raw_to_ppm(raw):
    try:
        raw_val = max(0, min(4095, int(raw)))
    except (TypeError, ValueError):
        return None
    # Simple scaling to 0-40 ppm range for dashboard display
    return round((raw_val / 4095) * 40, 1)

def coerce_float(val):
    try:
        return float(val)
    except (TypeError, ValueError):
        return None

@app.route("/api/data", methods=["POST"])
def ingest_sensor_data():
    payload = request.get_json(silent=True) or {}
    temperature = coerce_float(payload.get("temperature"))
    humidity = coerce_float(payload.get("humidity"))
    ammonia_ppm = coerce_float(payload.get("ammonia"))
    mq_raw = payload.get("mq_raw")

    if ammonia_ppm is None and mq_raw is not None:
        ammonia_ppm = mq_raw_to_ppm(mq_raw)

    light = coerce_float(payload.get("light") or payload.get("lux"))

    errors = []
    if temperature is None:
        errors.append("temperature")
    if humidity is None:
        errors.append("humidity")
    if ammonia_ppm is None:
        errors.append("ammonia or mq_raw")
    if light is None:
        # default to mid-range if not provided
        light = 25.0

    if errors:
        return jsonify({"error": f"Missing/invalid fields: {', '.join(errors)}"}), 400

    reading = {
        "timestamp": datetime.datetime.now().isoformat(),
        "temperature": round(temperature, 2),
        "humidity": round(humidity, 2),
        "ammonia": round(ammonia_ppm, 2),
        "light": round(light, 2)
    }

    save_reading(reading)
    return jsonify({"status": "ok", "stored": reading})

@app.route("/api/latest")
def latest():
    conn = db()
    c = conn.cursor()
    c.execute("SELECT timestamp, temperature, humidity, ammonia, light FROM readings ORDER BY id DESC LIMIT 1")
    row = c.fetchone()
    conn.close()

    if not row:
        return jsonify({"error": "No data available"}), 404

    latest = {"timestamp": row[0], "temperature": row[1], "humidity": row[2], "ammonia": row[3], "light": row[4]}

    alerts = []
    # Temperature thresholds: ideal 18-22°C; warn 15-18 or 22-25; danger <15 or >25
    temp = latest["temperature"] or 0
    if temp < 15:
        alerts.append(f"🥶 Low Temperature Critical: {temp} °C (min 15 °C)")
    elif temp > 25:
        alerts.append(f"🔥 High Temperature Critical: {temp} °C (max 25 °C)")
    elif temp < 18:
        alerts.append(f"⚠️ Low Temperature Warning: {temp} °C (ideal 18-22 °C)")
    elif temp > 22:
        alerts.append(f"⚠️ High Temperature Warning: {temp} °C (ideal 18-22 °C)")

    # Humidity thresholds: ideal 50-70%; warn 30-50 or 70-80; danger <30 or >80
    hum = latest["humidity"] or 0
    if hum < 30:
        alerts.append(f"🌬️ Low Humidity Critical: {hum} % (min 30%)")
    elif hum > 80:
        alerts.append(f"💧 High Humidity Critical: {hum} % (max 80%)")
    elif hum < 50:
        alerts.append(f"⚠️ Low Humidity Warning: {hum} % (ideal 50-70%)")
    elif hum > 70:
        alerts.append(f"⚠️ High Humidity Warning: {hum} % (ideal 50-70%)")

    # Ammonia thresholds: ideal <10 ppm; warn 10-25; danger >25
    amm = latest["ammonia"] or 0
    if amm > 25:
        alerts.append(f"☠️ High Ammonia Critical: {amm} ppm (>25 ppm)")
    elif amm >= 10:
        alerts.append(f"⚠️ Ammonia Warning: {amm} ppm (ideal <10 ppm)")

    # Light thresholds: ideal 20-30 lux; warn 10-20 or 30-50; danger <10 or >50
    lux = latest["light"] or 0
    if lux < 10:
        alerts.append(f"🌑 Low Light Critical: {lux} lux (min 10 lux)")
    elif lux > 50:
        alerts.append(f"🔆 High Light Critical: {lux} lux (max 50 lux)")
    elif lux < 20:
        alerts.append(f"⚠️ Low Light Warning: {lux} lux (ideal 20-30 lux)")
    elif lux > 30:
        alerts.append(f"⚠️ High Light Warning: {lux} lux (ideal 20-30 lux)")

    return jsonify({**latest, "alerts": alerts})

@app.route("/api/history")
def history():
    conn = db()
    c = conn.cursor()
    c.execute("""
        SELECT timestamp, temperature, humidity, ammonia, light
        FROM (
            SELECT timestamp, temperature, humidity, ammonia, light, id
            FROM readings
            ORDER BY id DESC
            LIMIT 50
        )
        ORDER BY id ASC
    """)
    rows = c.fetchall()
    conn.close()

    history_data = [
        {"timestamp": r[0], "temperature": r[1], "humidity": r[2], "ammonia": r[3], "light": r[4]}
        for r in rows
    ]
    return jsonify(history_data)

EVENT_CATEGORY_LABELS = {
    "arrival": "Chick Arrival",
    "vaccination": "Vaccination",
    "sale": "Sale / Dispatch",
    "maintenance": "Maintenance",
    "other": "General"
}

def _valid_date(date_str):
    try:
        datetime.datetime.strptime(date_str, "%Y-%m-%d")
        return True
    except (TypeError, ValueError):
        return False

@app.route("/api/schedule", methods=["GET"])
def get_schedule():
    start = (request.args.get("start") or "").strip()
    end = (request.args.get("end") or "").strip()
    params = []
    where = ""
    if start and end and _valid_date(start) and _valid_date(end):
        where = "WHERE date BETWEEN ? AND ?"
        params = [start, end]

    conn = db()
    c = conn.cursor()
    c.execute(f"""
        SELECT id, date, category, title, notes
        FROM schedule_events
        {where}
        ORDER BY date ASC, id ASC
    """, params)
    rows = c.fetchall()
    conn.close()

    events = [
        {"id": r[0], "date": r[1], "category": r[2], "title": r[3], "notes": r[4] or ""}
        for r in rows
    ]
    return jsonify(events)

@app.route("/api/schedule", methods=["POST"])
def create_schedule_event():
    payload = request.get_json(silent=True) or {}
    date = (payload.get("date") or "").strip()
    category = (payload.get("category") or "other").strip().lower()
    title = (payload.get("title") or "").strip()
    notes = (payload.get("notes") or "").strip()

    if not _valid_date(date):
        return jsonify({"error": "Invalid date. Use YYYY-MM-DD."}), 400

    if category not in EVENT_CATEGORY_LABELS:
        category = "other"

    if not title:
        title = EVENT_CATEGORY_LABELS[category]

    conn = db()
    c = conn.cursor()
    created_at = datetime.datetime.now().isoformat()
    c.execute("""
        INSERT INTO schedule_events (date, category, title, notes, created_at)
        VALUES (?, ?, ?, ?, ?)
    """, (date, category, title, notes, created_at))
    event_id = c.lastrowid
    conn.commit()
    conn.close()

    return jsonify({
        "id": event_id,
        "date": date,
        "category": category,
        "title": title,
        "notes": notes
    }), 201

@app.route("/api/schedule/<int:event_id>", methods=["DELETE"])
def delete_schedule_event(event_id):
    conn = db()
    c = conn.cursor()
    c.execute("DELETE FROM schedule_events WHERE id=?", (event_id,))
    deleted = c.rowcount
    conn.commit()
    conn.close()
    if deleted:
        return jsonify({"status": "deleted"})
    return jsonify({"error": "Event not found"}), 404

@app.route("/download_csv")
def download_csv():
    conn = db()
    c = conn.cursor()
    c.execute("SELECT timestamp, temperature, humidity, ammonia, light FROM readings ORDER BY id DESC")
    rows = c.fetchall()
    conn.close()

    def generate():
        buffer = io.StringIO()
        writer = csv.writer(buffer)
        writer.writerow(["Timestamp", "Temperature (°C)", "Humidity (%)", "Ammonia (ppm)", "Light (lux)"])
        yield buffer.getvalue()
        buffer.seek(0); buffer.truncate(0)
        for row in rows:
            writer.writerow(row)
            yield buffer.getvalue()
            buffer.seek(0); buffer.truncate(0)

    return Response(generate(),
                    mimetype="text/csv",
                    headers={"Content-Disposition": "attachment; filename=poultry_data.csv"})

@app.route("/")
def dashboard():
    return render_template("dashboard.html")

def slugify(s):
    s = re.sub(r"[^A-Za-z0-9]+", "-", s).strip("-")
    return s.upper()

def suggest_sku(name):
    base = slugify(name)[:8] or "ITEM"
    conn = db()
    c = conn.cursor()
    like = f"{base}%"
    c.execute("SELECT sku FROM inventory WHERE sku LIKE ? ORDER BY sku DESC LIMIT 1", (like,))
    row = c.fetchone()
    conn.close()
    if not row:
        return f"{base}-001"
    m = re.search(r"(\d+)$", row[0] or "")
    n = int(m.group(1)) + 1 if m else 1
    return f"{base}-{n:03d}"

def get_item(item_id):
    conn = db()
    c = conn.cursor()
    c.execute("SELECT id,name,sku,category,unit,unit_factor,quantity,reorder_level,target_level,avg_cost,last_updated FROM inventory WHERE id=?", (item_id,))
    row = c.fetchone()
    conn.close()
    return row

def set_item_qty_cost(item_id, new_qty, new_avg_cost):
    conn = db()
    c = conn.cursor()
    c.execute("UPDATE inventory SET quantity=?, avg_cost=?, last_updated=? WHERE id=?",
              (new_qty, new_avg_cost, datetime.datetime.now().isoformat(), item_id))
    conn.commit()
    conn.close()

def record_tx(item_id, tx_type, qty, unit_price, profit, party, note):
    conn = db()
    c = conn.cursor()
    total = (qty or 0) * (unit_price or 0)
    c.execute("""
        INSERT INTO transactions (timestamp, item_id, type, quantity, unit_price, total, profit, party, note)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (datetime.datetime.now().isoformat(), item_id, tx_type, qty, unit_price, total, profit, party, note))
    conn.commit()
    conn.close()

@app.route("/erp", methods=["GET"])
def erp_home():
    q = (request.args.get("q") or "").strip()
    conn = db()
    c = conn.cursor()
    if q:
        like = f"%{q}%"
        c.execute("""
            SELECT id,name,sku,category,unit,unit_factor,quantity,reorder_level,target_level,avg_cost,last_updated
            FROM inventory
            WHERE name LIKE ? OR sku LIKE ? OR category LIKE ?
            ORDER BY name COLLATE NOCASE
        """, (like, like, like))
    else:
        c.execute("""
            SELECT id,name,sku,category,unit,unit_factor,quantity,reorder_level,target_level,avg_cost,last_updated
            FROM inventory
            ORDER BY name COLLATE NOCASE
        """)
    items = c.fetchall()

    total_items = len(items)
    low_stock = sum(1 for r in items if (r[6] or 0) <= (r[7] or 0))
    inv_value = sum((r[6] or 0) * (r[9] or 0) for r in items)

    c.execute("""
        SELECT t.id, t.timestamp, i.name, i.sku, t.type, t.quantity, t.unit_price, t.total, t.profit, t.party, t.note
        FROM transactions t
        LEFT JOIN inventory i ON i.id = t.item_id
        ORDER BY t.id DESC
        LIMIT 50
    """)
    last_tx = c.fetchall()
    conn.close()

    return render_template("erp.html",
                           items=items,
                           total_items=total_items,
                           low_stock=low_stock,
                           inv_value=inv_value,
                           last_tx=last_tx,
                           query=q)

@app.route("/erp/inventory/add", methods=["POST"])
def erp_add_item():
    name = request.form.get("name", "").strip()
    sku = (request.form.get("sku") or "").strip()
    category = (request.form.get("category") or "").strip()
    unit = (request.form.get("unit") or "").strip()
    unit_factor = float(request.form.get("unit_factor") or 1)
    quantity = float(request.form.get("quantity") or 0)
    avg_cost = float(request.form.get("avg_cost") or 0)
    reorder_level = float(request.form.get("reorder_level") or 0)
    target_level = float(request.form.get("target_level") or 0)
    if not name:
        return redirect(url_for("erp_home"))

    if not sku:
        sku = suggest_sku(name)

    ts = datetime.datetime.now().isoformat()
    conn = db()
    c = conn.cursor()
    c.execute("""
        INSERT INTO inventory (name, sku, category, unit, unit_factor, quantity, reorder_level, target_level, avg_cost, last_updated)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (name, sku, category, unit, unit_factor, quantity, reorder_level, target_level, avg_cost, ts))
    item_id = c.lastrowid
    conn.commit()
    conn.close()

    if quantity > 0:
        record_tx(item_id, "purchase", quantity, avg_cost, 0, "", f"Opening stock @ {avg_cost}")

    return redirect(url_for("erp_home"))

@app.route("/erp/inventory/edit/<int:item_id>", methods=["POST"])
def erp_edit_item(item_id):
    name = request.form.get("name", "").strip()
    sku = (request.form.get("sku") or "").strip() or suggest_sku(name or "ITEM")
    category = (request.form.get("category") or "").strip()
    unit = (request.form.get("unit") or "").strip()
    unit_factor = float(request.form.get("unit_factor") or 1)
    reorder_level = float(request.form.get("reorder_level") or 0)
    target_level = float(request.form.get("target_level") or 0)

    conn = db()
    c = conn.cursor()
    c.execute("""
        UPDATE inventory
        SET name=?, sku=?, category=?, unit=?, unit_factor=?, reorder_level=?, target_level=?, last_updated=?
        WHERE id=?
    """, (name, sku, category, unit, unit_factor, reorder_level, target_level, datetime.datetime.now().isoformat(), item_id))
    conn.commit()
    conn.close()
    return redirect(url_for("erp_home"))

@app.route("/erp/inventory/delete/<int:item_id>", methods=["POST"])
def erp_delete_item(item_id):
    conn = db()
    c = conn.cursor()
    c.execute("DELETE FROM transactions WHERE item_id=?", (item_id,))
    c.execute("DELETE FROM inventory WHERE id=?", (item_id,))
    conn.commit()
    conn.close()
    return redirect(url_for("erp_home"))

@app.route("/erp/inventory/increase/<int:item_id>", methods=["POST"])
def erp_increase(item_id):
    delta = float(request.form.get("delta") or 0)
    unit_price = float(request.form.get("unit_price") or 0)
    if delta <= 0:
        return redirect(url_for("erp_home"))

    item = get_item(item_id)
    if not item:
        return redirect(url_for("erp_home"))

    curr_qty = float(item[6] or 0)
    curr_cost = float(item[9] or 0)

    new_qty = curr_qty + delta
    if new_qty <= 0:
        new_avg = 0
    else:
        new_avg = ((curr_qty * curr_cost) + (delta * unit_price)) / new_qty

    set_item_qty_cost(item_id, new_qty, new_avg)
    record_tx(item_id, "purchase", delta, unit_price, 0, request.form.get("party") or "", request.form.get("note") or "")
    return redirect(url_for("erp_home"))

@app.route("/erp/inventory/decrease/<int:item_id>", methods=["POST"])
def erp_decrease(item_id):
    delta = float(request.form.get("delta") or 0)
    unit_price = float(request.form.get("unit_price") or 0)
    if delta <= 0:
        return redirect(url_for("erp_home"))

    item = get_item(item_id)
    if not item:
        return redirect(url_for("erp_home"))

    curr_qty = float(item[6] or 0)
    curr_cost = float(item[9] or 0)

    if delta > curr_qty:
        delta = curr_qty

    new_qty = max(0.0, curr_qty - delta)
    set_item_qty_cost(item_id, new_qty, curr_cost)

    profit = (unit_price - curr_cost) * delta
    record_tx(item_id, "sale", delta, unit_price, profit, request.form.get("party") or "", request.form.get("note") or "")
    return redirect(url_for("erp_home"))

@app.route("/erp/transactions/add", methods=["POST"])
def erp_add_tx():
    item_id = int(request.form.get("item_id"))
    tx_type = request.form.get("type")
    qty = float(request.form.get("quantity") or 0)
    unit_price = float(request.form.get("unit_price") or 0)
    party = request.form.get("party") or ""
    note = request.form.get("note") or ""

    if qty <= 0:
        return redirect(url_for("erp_home"))

    item = get_item(item_id)
    if not item:
        return redirect(url_for("erp_home"))

    curr_qty = float(item[6] or 0)
    curr_cost = float(item[9] or 0)

    if tx_type == "purchase":
        new_qty = curr_qty + qty
        if new_qty <= 0:
            new_avg = 0
        else:
            new_avg = ((curr_qty * curr_cost) + (qty * unit_price)) / new_qty
        set_item_qty_cost(item_id, new_qty, new_avg)
        record_tx(item_id, "purchase", qty, unit_price, 0, party, note)

    elif tx_type == "sale":
        if qty > curr_qty:
            qty = curr_qty
        new_qty = max(0.0, curr_qty - qty)
        set_item_qty_cost(item_id, new_qty, curr_cost)
        profit = (unit_price - curr_cost) * qty
        record_tx(item_id, "sale", qty, unit_price, profit, party, note)

    elif tx_type == "adjustment":
        new_qty = max(0.0, curr_qty + qty)
        set_item_qty_cost(item_id, new_qty, curr_cost)
        record_tx(item_id, "adjustment", qty, unit_price, 0, party, note)

    return redirect(url_for("erp_home"))

@app.route("/erp/inventory/export_csv")
def erp_inventory_export():
    conn = db()
    c = conn.cursor()
    c.execute("""
        SELECT id,name,sku,category,unit,unit_factor,quantity,reorder_level,target_level,avg_cost,last_updated
        FROM inventory ORDER BY name COLLATE NOCASE
    """)
    rows = c.fetchall()
    conn.close()

    def generate():
        buffer = io.StringIO()
        writer = csv.writer(buffer)
        writer.writerow(["ID","Name","Item Code","Category","Unit","Unit Factor","Qty","Reorder Level","Target Level","Avg Cost","Value","Last Updated"])
        yield buffer.getvalue()
        buffer.seek(0); buffer.truncate(0)
        for r in rows:
            qty = r[6] or 0
            avg = r[9] or 0
            value = qty * avg
            writer.writerow([r[0], r[1], r[2] or "", r[3] or "", r[4] or "", r[5] or 1, f"{qty:.4f}", f"{(r[7] or 0):.4f}", f"{(r[8] or 0):.4f}", f"{avg:.2f}", f"{value:.2f}", r[10] or ""])
            yield buffer.getvalue()
            buffer.seek(0); buffer.truncate(0)

    return Response(generate(), mimetype="text/csv",
                    headers={"Content-Disposition": "attachment; filename=inventory.csv"})

@app.route("/erp/transactions/export_csv")
def erp_tx_export():
    conn = db()
    c = conn.cursor()
    c.execute("""
        SELECT t.id, t.timestamp, i.name, i.sku, t.type, t.quantity, t.unit_price, t.total, t.profit, t.party, t.note
        FROM transactions t
        LEFT JOIN inventory i ON i.id = t.item_id
        ORDER BY t.id DESC
    """)
    rows = c.fetchall()
    conn.close()

    def generate():
        buffer = io.StringIO()
        writer = csv.writer(buffer)
        writer.writerow(["ID","Time","Item","Item Code","Type","Qty","Unit Price","Total","Profit","Party","Note"])
        yield buffer.getvalue()
        buffer.seek(0); buffer.truncate(0)
        for r in rows:
            writer.writerow([r[0], r[1], r[2], r[3] or "", r[4], f"{(r[5] or 0):.4f}", f"{(r[6] or 0):.2f}", f"{(r[7] or 0):.2f}", f"{(r[8] or 0):.2f}", r[9] or "", r[10] or ""])
            yield buffer.getvalue()
            buffer.seek(0); buffer.truncate(0)

    return Response(generate(), mimetype="text/csv",
                    headers={"Content-Disposition": "attachment; filename=transactions.csv"})

USE_SIM_DATA = (os.environ.get("USE_SIM_DATA", "1").lower() in ("1", "true", "yes", "on"))

if __name__ == "__main__":
    if USE_SIM_DATA:
        threading.Thread(target=auto_generate_data, daemon=True).start()
    app.run(debug=True)