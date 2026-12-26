"""ExamWatch: Flask + SQLite backend. Stores flags for a human to review."""
import base64
import csv
import hashlib
import io
import os
import secrets
import sqlite3
from datetime import datetime, timedelta, timezone

from flask import Flask, Response, abort, g, jsonify, request, send_from_directory

import ai

KINDS = set(ai.KINDS)
STATUSES = set(ai.STATUSES)
MAX_SNAPSHOT = 300_000  # bytes of decoded JPEG

SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions(
  id INTEGER PRIMARY KEY, name TEXT NOT NULL, created TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS events(
  id INTEGER PRIMARY KEY,
  session_id INTEGER NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
  student INTEGER NOT NULL, kind TEXT NOT NULL,
  at_seconds REAL NOT NULL, duration REAL NOT NULL,
  status TEXT NOT NULL DEFAULT 'pending', note TEXT NOT NULL DEFAULT '',
  snapshot BLOB);
CREATE TABLE IF NOT EXISTS api_keys(
  id INTEGER PRIMARY KEY AUTOINCREMENT, label TEXT NOT NULL, scope TEXT NOT NULL,
  hash TEXT NOT NULL UNIQUE, expires TEXT NOT NULL, last_used TEXT NOT NULL DEFAULT '',
  uses INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS students(
  roll_no TEXT PRIMARY KEY, name TEXT NOT NULL, course TEXT NOT NULL DEFAULT '',
  seat TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS malpractice(
  id INTEGER PRIMARY KEY,
  event_id INTEGER UNIQUE REFERENCES events(id) ON DELETE SET NULL,
  exam TEXT NOT NULL, roll_no TEXT NOT NULL, kind TEXT NOT NULL,
  at_seconds REAL NOT NULL, remarks TEXT NOT NULL,
  confirmed_at TEXT NOT NULL, snapshot BLOB);
"""


def create_app(db_path=None, password=None):
    app = Flask(__name__, static_folder="static", static_url_path="/static")
    app.config["MAX_CONTENT_LENGTH"] = 1_000_000
    db_path = db_path or os.environ.get("DB_PATH", "examwatch.db")
    password = password or os.environ.get("APP_PASSWORD")
    if not password:
        password = secrets.token_urlsafe(9)
        print(f"\n  APP_PASSWORD not set. Temporary password: {password}\n", flush=True)

    device_token = os.environ.get("DEVICE_TOKEN", "")
    control = {"monitoring": True}

    with sqlite3.connect(db_path) as conn:
        conn.executescript(SCHEMA)
        if "roll_no" not in [r[1] for r in conn.execute("PRAGMA table_info(events)")]:
            conn.execute("ALTER TABLE events ADD COLUMN roll_no TEXT NOT NULL DEFAULT ''")

    def db():
        if "db" not in g:
            g.db = sqlite3.connect(db_path)
            g.db.row_factory = sqlite3.Row
            g.db.execute("PRAGMA foreign_keys = ON")
        return g.db

    @app.teardown_appcontext
    def close(_exc):
        conn = g.pop("db", None)
        if conn:
            conn.close()

    @app.before_request
    def guard():
        if request.path.startswith("/api/device/"):
            # The pager gets its own token, limited to these two routes.
            token = request.headers.get("X-Device-Token", "")
            if not device_token or not secrets.compare_digest(token.encode(), device_token.encode()):
                abort(401)
            return None
        if request.path.startswith("/api/v1/"):
            # Integration keys: each one reaches only the routes of its scope.
            digest = hashlib.sha256(request.headers.get("X-API-Key", "").encode()).hexdigest()
            row = db().execute("SELECT * FROM api_keys WHERE hash=?", (digest,)).fetchone()
            now = datetime.now(timezone.utc).isoformat(timespec="seconds")
            if not row or row["expires"] < now:
                abort(401)
            needed = {"/api/v1/register": "read", "/api/v1/flags": "flag"}.get(request.path)
            if row["scope"] != needed:
                abort(403)
            if request.method == "POST" and not request.is_json:
                abort(415)
            db().execute("UPDATE api_keys SET last_used=?, uses=uses+1 WHERE id=?", (now, row["id"]))
            db().commit()
            return None
        auth = request.authorization
        given = (auth.password or "") if auth else ""
        if not secrets.compare_digest(given.encode(), password.encode()):
            return Response("Login required", 401,
                            {"WWW-Authenticate": 'Basic realm="ExamWatch"'})
        # JSON-only writes block cross-site form posts.
        if request.method in ("POST", "PATCH") and not request.is_json:
            abort(415)

    def body():
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            abort(400, "expected a JSON object")
        return data

    def session_or_404(sid):
        row = db().execute("SELECT * FROM sessions WHERE id=?", (sid,)).fetchone()
        return row or abort(404)

    @app.get("/")
    def index():
        return send_from_directory("static", "index.html")

    def pager_state():
        pending = db().execute(
            "SELECT COUNT(*) FROM events WHERE status='pending' AND "
            "session_id=(SELECT MAX(id) FROM sessions)").fetchone()[0]
        return Response(f"{int(control['monitoring'])},{pending}", mimetype="text/plain")

    @app.get("/api/device/state")
    def device_state():
        return pager_state()

    @app.post("/api/device/toggle")
    def device_toggle():
        control["monitoring"] = not control["monitoring"]
        return pager_state()

    @app.get("/api/control")
    def get_control():
        return jsonify(control)

    @app.post("/api/control")
    def set_control():
        value = body().get("monitoring")
        if not isinstance(value, bool):
            abort(400, "monitoring must be true or false")
        control["monitoring"] = value
        return jsonify(control)

    @app.get("/api/sessions")
    def list_sessions():
        rows = db().execute(
            "SELECT s.*, COUNT(e.id) AS events FROM sessions s "
            "LEFT JOIN events e ON e.session_id = s.id "
            "GROUP BY s.id ORDER BY s.id DESC").fetchall()
        return jsonify([dict(r) for r in rows])

    @app.post("/api/sessions")
    def new_session():
        name = str(body().get("name", "")).strip()[:100]
        if not name:
            abort(400, "name required")
        created = datetime.now(timezone.utc).isoformat(timespec="seconds")
        cur = db().execute("INSERT INTO sessions(name, created) VALUES(?,?)", (name, created))
        db().commit()
        return jsonify(id=cur.lastrowid, name=name, created=created), 201

    @app.delete("/api/sessions/<int:sid>")
    def delete_session(sid):
        session_or_404(sid)
        db().execute("DELETE FROM sessions WHERE id=?", (sid,))
        db().commit()
        return "", 204

    @app.get("/api/sessions/<int:sid>/events")
    def list_events(sid):
        session_or_404(sid)
        rows = db().execute(
            "SELECT id, student, roll_no, kind, at_seconds, duration, status, note, "
            "snapshot IS NOT NULL AS has_snapshot FROM events "
            "WHERE session_id=? ORDER BY at_seconds", (sid,)).fetchall()
        return jsonify([dict(r) for r in rows])

    @app.post("/api/sessions/<int:sid>/events")
    def new_event(sid):
        session_or_404(sid)
        d = body()
        try:
            student, kind = int(d["student"]), str(d["kind"])
            at, duration = float(d["at_seconds"]), float(d["duration"])
            snap = d.get("snapshot")
            if snap is not None:
                head, b64 = snap.split(",", 1)
                if head != "data:image/jpeg;base64":
                    raise ValueError
                snap = base64.b64decode(b64, validate=True)
                if not snap.startswith(b"\xff\xd8") or len(snap) > MAX_SNAPSHOT:
                    raise ValueError
            if kind not in KINDS or not (0 <= at < 1e7 and 0 <= duration < 1e7):
                raise ValueError
            if not 0 < student < 10**9:
                raise ValueError
        except (KeyError, TypeError, ValueError, AttributeError, OverflowError):
            abort(400, "invalid event")
        cur = db().execute(
            "INSERT INTO events(session_id, student, kind, at_seconds, duration, snapshot) "
            "VALUES(?,?,?,?,?,?)", (sid, student, kind, at, duration, snap))
        db().commit()
        return jsonify(id=cur.lastrowid), 201

    @app.get("/api/keys")
    def list_keys():
        rows = db().execute(
            "SELECT id, label, scope, expires, last_used, uses FROM api_keys ORDER BY id").fetchall()
        return jsonify(keys=[dict(r) for r in rows], llm=ai.enabled())

    @app.post("/api/keys")
    def create_key():
        d = body()
        label, scope, days = str(d.get("label", "")).strip()[:60], d.get("scope"), d.get("days", 30)
        if not label or scope not in ("read", "flag") or type(days) is not int or not 1 <= days <= 365:
            abort(400, "label, scope (read or flag) and days (1-365) are required")
        key = "ew_" + secrets.token_urlsafe(32)
        expires = (datetime.now(timezone.utc) + timedelta(days=days)).isoformat(timespec="seconds")
        db().execute("INSERT INTO api_keys(label, scope, hash, expires) VALUES(?,?,?,?)",
                     (label, scope, hashlib.sha256(key.encode()).hexdigest(), expires))
        db().commit()
        return jsonify(key=key), 201  # shown once; only the hash is stored

    @app.delete("/api/keys/<int:kid>")
    def revoke_key(kid):
        cur = db().execute("DELETE FROM api_keys WHERE id=?", (kid,))
        db().commit()
        return ("", 204) if cur.rowcount else abort(404)

    @app.get("/api/v1/register")
    def v1_register():
        return jsonify([dict(r) for r in records()])

    @app.post("/api/v1/flags")
    def v1_flag():
        latest = db().execute("SELECT MAX(id) FROM sessions").fetchone()[0]
        if latest is None:
            abort(400, "No exam session yet")
        return manual_flag(latest)

    @app.get("/api/students")
    def list_students():
        rows = db().execute("SELECT * FROM students ORDER BY roll_no").fetchall()
        return jsonify([dict(r) for r in rows])

    @app.post("/api/students")
    def save_student():
        d = body()
        values = [str(d.get(k, "")).strip()[:n] for k, n in
                  (("roll_no", 40), ("name", 100), ("course", 100), ("seat", 20))]
        if not values[0] or not values[1]:
            abort(400, "roll_no and name are required")
        db().execute(
            "INSERT INTO students VALUES(?,?,?,?) ON CONFLICT(roll_no) DO UPDATE SET "
            "name=excluded.name, course=excluded.course, seat=excluded.seat", values)
        db().commit()
        return "", 204

    @app.delete("/api/students/<path:roll>")
    def delete_student(roll):
        cur = db().execute("DELETE FROM students WHERE roll_no=?", (roll,))
        db().commit()
        return ("", 204) if cur.rowcount else abort(404)

    @app.post("/api/sessions/<int:sid>/manual")
    def manual_flag(sid):
        session_or_404(sid)
        d = body()
        roll, reason = str(d.get("roll_no", "")), str(d.get("reason", "")).strip()[:500]
        at = d.get("at_seconds", 0)
        if not db().execute("SELECT 1 FROM students WHERE roll_no=?", (roll,)).fetchone():
            abort(400, "unknown student")
        if not reason or type(at) not in (int, float) or not 0 <= at < 1e7:
            abort(400, "a reason and a valid time are required")
        cur = db().execute(
            "INSERT INTO events(session_id, student, roll_no, kind, at_seconds, duration, note) "
            "VALUES(?,0,?,'manual',?,0,?)", (sid, roll, at, reason))
        db().commit()
        return jsonify(id=cur.lastrowid), 201

    @app.patch("/api/events/<int:eid>")
    def review(eid):
        d = body()
        status, note = d.get("status"), str(d.get("note", ""))[:500]
        if not isinstance(status, str) or status not in STATUSES:
            abort(400, "invalid status")
        roll = str(d.get("roll_no", "")).strip()[:40]
        if status == "confirmed" and not roll:
            abort(400, "roll_no is required to confirm")
        cur = db().execute("UPDATE events SET status=?, note=? WHERE id=?", (status, note, eid))
        if not cur.rowcount:
            abort(404)
        if status == "confirmed":
            db().execute(
                "INSERT INTO malpractice(event_id, exam, roll_no, kind, at_seconds, remarks, "
                "confirmed_at, snapshot) SELECT e.id, s.name, ?, e.kind, e.at_seconds, ?, ?, "
                "e.snapshot FROM events e JOIN sessions s ON s.id = e.session_id WHERE e.id=? "
                "ON CONFLICT(event_id) DO UPDATE SET roll_no=excluded.roll_no, "
                "remarks=excluded.remarks, confirmed_at=excluded.confirmed_at",
                (roll, note, datetime.now(timezone.utc).isoformat(timespec="seconds"), eid))
        else:
            db().execute("DELETE FROM malpractice WHERE event_id=?", (eid,))
        db().commit()
        return "", 204

    columns = ["id", "exam", "roll_no", "kind", "at_seconds", "remarks", "confirmed_at"]

    def records():
        return db().execute(
            f"SELECT {', '.join(columns)} FROM malpractice ORDER BY id DESC").fetchall()

    @app.get("/api/malpractice")
    def register():
        return jsonify([dict(r) for r in records()])

    @app.get("/api/malpractice.csv")
    def register_csv():
        out = io.StringIO()
        writer = csv.writer(out)
        writer.writerow(columns)
        for r in records():
            # Stop spreadsheet formula injection from typed or file-derived text.
            writer.writerow([
                "'" + v if isinstance(v, str) and v.startswith(("=", "+", "-", "@", "\t", "\r"))
                else v for v in r])
        return Response(out.getvalue(), mimetype="text/csv", headers={
            "Content-Disposition": "attachment; filename=malpractice.csv"})

    @app.delete("/api/malpractice/<int:rid>")
    def delete_record(rid):
        row = db().execute("SELECT event_id FROM malpractice WHERE id=?", (rid,)).fetchone()
        if not row:
            abort(404)
        db().execute("UPDATE events SET status='pending' WHERE id=?", (row["event_id"],))
        db().execute("DELETE FROM malpractice WHERE id=?", (rid,))
        db().commit()
        return "", 204

    @app.get("/api/events/<int:eid>/snapshot")
    def snapshot(eid):
        row = db().execute("SELECT snapshot FROM events WHERE id=?", (eid,)).fetchone()
        if not row or row["snapshot"] is None:
            abort(404)
        return Response(row["snapshot"], mimetype="image/jpeg",
                        headers={"X-Content-Type-Options": "nosniff"})

    def llm(fn, arg):
        if not ai.enabled():
            abort(503, "Set ANTHROPIC_API_KEY to use this feature")
        try:
            return fn(arg)
        except (OSError, ValueError, KeyError):
            app.logger.exception("LLM request failed")
            abort(502, "LLM request failed; see the server log")

    @app.post("/api/sessions/<int:sid>/report")
    def make_report(sid):
        session_or_404(sid)
        rows = db().execute(
            "SELECT student, kind, at_seconds, duration, status, note FROM events "
            "WHERE session_id=? ORDER BY at_seconds LIMIT 500", (sid,)).fetchall()
        if not rows:
            abort(400, "No flags to report")
        return jsonify(text=llm(ai.report, [dict(r) for r in rows]))

    @app.post("/api/query")
    def query():
        text = str(body().get("text", "")).strip()[:300]
        if not text:
            abort(400, "text required")
        return jsonify(filter=llm(ai.parse_query, text))

    @app.post("/api/similarity")
    def compare():
        answers = body().get("answers")
        if not (isinstance(answers, list) and 2 <= len(answers) <= 100 and all(
                isinstance(a, dict) and isinstance(a.get("student"), str)
                and isinstance(a.get("text"), str) for a in answers)):
            abort(400, "need 2 to 100 answers")
        return jsonify(pairs=ai.similarity(answers))

    @app.errorhandler(400)
    @app.errorhandler(502)
    @app.errorhandler(503)
    def explain(err):
        return jsonify(error=err.description), err.code

    @app.get("/api/sessions/<int:sid>/export.csv")
    def export(sid):
        session_or_404(sid)
        out = io.StringIO()
        writer = csv.writer(out)
        writer.writerow(["student", "kind", "at_seconds", "duration", "status", "note"])
        for r in db().execute(
                "SELECT student, kind, at_seconds, duration, status, note FROM events "
                "WHERE session_id=? ORDER BY at_seconds", (sid,)):
            row = list(r)
            if row[5].startswith(("=", "+", "-", "@", "\t", "\r")):
                row[5] = "'" + row[5]  # stop spreadsheet formula injection
            writer.writerow(row)
        return Response(out.getvalue(), mimetype="text/csv", headers={
            "Content-Disposition": f"attachment; filename=session-{sid}.csv"})

    return app


def load_env(path=".env"):
    """Read KEY=value lines. Variables already set in the terminal win."""
    if os.path.exists(path):
        with open(path, encoding="utf-8-sig") as f:
            for line in f:
                key, sep, value = line.strip().partition("=")
                if sep and value.strip() and not key.startswith("#"):
                    os.environ.setdefault(key.strip(), value.strip().strip("\"'"))


if __name__ == "__main__":
    load_env()
    create_app().run(host=os.environ.get("HOST", "127.0.0.1"),
                     port=int(os.environ.get("PORT", 5000)))
