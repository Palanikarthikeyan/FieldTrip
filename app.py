"""FieldTripTracker: a Streamlit field service tracking demonstration."""

from __future__ import annotations

import base64
import csv
import hashlib
import hmac
import io
import json
import math
import os
import secrets
import sqlite3
from contextlib import closing
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any

import streamlit as st
import streamlit.components.v1 as components
import pydeck as pdk
from streamlit.errors import StreamlitSecretNotFoundError


ROOT = Path(__file__).resolve().parent
DB_PATH = Path(os.environ.get("FIELDTRIP_DB", ROOT / "fieldtrip.db"))
STALE_AFTER_SECONDS = 60
GPS_COMPONENT = components.declare_component(
    "fieldtrip_tracker", path=str(ROOT / "gps_component")
)
AUTH_COOKIE_COMPONENT = GPS_COMPONENT
AUTH_COOKIE_NAME = "fieldtrip_auth"
AUTH_SESSION_SECONDS = 60 * 60 * 24 * 30

IST = timezone(timedelta(hours=5, minutes=30), name="IST")
UTC = timezone.utc

STATUS_COLORS = {
    "Travelling": "#16a34a",
    "Waiting / traffic": "#f59e0b",
    "Reached": "#2563eb",
    "Service": "#9333ea",
    "Completed": "#0891b2",
    "No signal": "#dc2626",
    "Off duty": "#64748b",
}

ACTION_STATUS = {
    "start_shift": "Travelling",
    "reached": "Reached",
    "start_service": "Service",
    "finish_service": "Travelling",
    "waiting": "Waiting / traffic",
    "resume_travel": "Travelling",
    "end_shift": "Off duty",
}

ALLOWED_ACTIONS = {
    None: {"start_shift"},
    "Off duty": {"start_shift"},
    "Travelling": {"reached", "waiting", "end_shift"},
    "Waiting / traffic": {"resume_travel", "reached", "end_shift"},
    "Reached": {"start_service", "start_shift", "end_shift"},
    "Service": {"finish_service", "end_shift"},
}

def now_utc() -> datetime:
    return datetime.now(UTC).replace(microsecond=0)


def to_iso(value: datetime | None = None) -> str:
    return (value or now_utc()).astimezone(UTC).replace(microsecond=0).isoformat()


def secret_value(key: str, default: Any = None) -> Any:
    try:
        return st.secrets.get(key, default)
    except StreamlitSecretNotFoundError:
        return default


def local_stamp(value: str | None) -> str:
    if not value:
        return "—"
    try:
        return datetime.fromisoformat(value).astimezone(IST).strftime("%d %b %Y, %I:%M:%S %p")
    except (TypeError, ValueError):
        return str(value)


def date_bounds(start_day: date, end_day: date) -> tuple[str, str]:
    start = datetime.combine(start_day, time.min, tzinfo=IST).astimezone(UTC)
    end = datetime.combine(end_day + timedelta(days=1), time.min, tzinfo=IST).astimezone(UTC)
    return to_iso(start), to_iso(end)


def connect_db() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(DB_PATH, timeout=15)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


def hash_pin(pin: str, salt: str | None = None) -> tuple[str, str]:
    salt = salt or secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", pin.encode("utf-8"), salt.encode("utf-8"), 180_000)
    return digest.hex(), salt


def verify_pin(pin: str, digest: str, salt: str) -> bool:
    candidate, _ = hash_pin(pin, salt)
    return hmac.compare_digest(candidate, digest)


def configured_engineers() -> list[dict[str, Any]]:
    configured = secret_value("engineers")
    if not configured:
        return []
    result = []
    seen_ids: set[int] = set()
    seen_names: set[str] = set()
    for row in configured:
        try:
            engineer_id = int(row["id"])
            name = str(row["name"]).strip()[:80]
            pin = str(row["pin"])
        except (KeyError, TypeError, ValueError):
            continue
        if engineer_id > 0 and name and pin and not pin.lower().startswith("changeme"):
            if engineer_id in seen_ids or name.casefold() in seen_names:
                return []
            result.append({"id": engineer_id, "name": name, "pin": pin})
            seen_ids.add(engineer_id)
            seen_names.add(name.casefold())
    return result


def security_configuration_ready() -> bool:
    admin_password = str(secret_value("admin_password", os.environ.get("FIELDTRIP_ADMIN_PASSWORD", "")))
    return bool(admin_password) and not admin_password.lower().startswith("replace-") and bool(configured_engineers())


def security_configuration_warnings() -> list[str]:
    warnings = []
    admin_password = str(secret_value("admin_password", os.environ.get("FIELDTRIP_ADMIN_PASSWORD", "")))
    if admin_password and len(admin_password) < 12:
        warnings.append("Use an admin password of at least 12 characters before sharing the app.")
    configured = secret_value("engineers", []) or []
    if any(len(str(row.get("pin", ""))) < 8 for row in configured):
        warnings.append("Some engineer PINs are shorter than 8 characters. Reset them in Team and access before sharing the app.")
    return warnings


def _auth_signing_key() -> bytes:
    password = str(secret_value("admin_password", os.environ.get("FIELDTRIP_ADMIN_PASSWORD", "")))
    return hashlib.sha256(("FieldTripTracker session:" + password).encode("utf-8")).digest()


def create_auth_token(role: str, engineer_id: int | None = None) -> str:
    payload = {"role": role, "engineer_id": engineer_id, "expires": int(datetime.now(UTC).timestamp()) + AUTH_SESSION_SECONDS}
    encoded = base64.urlsafe_b64encode(json.dumps(payload, separators=(",", ":")).encode()).decode().rstrip("=")
    signature = hmac.new(_auth_signing_key(), encoded.encode("ascii"), hashlib.sha256).hexdigest()
    return f"{encoded}.{signature}"


def verify_auth_token(token: str | None) -> dict[str, Any] | None:
    if not token or "." not in token:
        return None
    encoded, supplied_signature = token.rsplit(".", 1)
    expected_signature = hmac.new(_auth_signing_key(), encoded.encode("ascii"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(supplied_signature, expected_signature):
        return None
    try:
        padded = encoded + "=" * (-len(encoded) % 4)
        payload = json.loads(base64.urlsafe_b64decode(padded).decode("utf-8"))
        role = payload.get("role")
        engineer_id = payload.get("engineer_id")
        if int(payload.get("expires", 0)) <= int(datetime.now(UTC).timestamp()):
            return None
        if role == "admin":
            return {"role": "admin", "engineer_id": None}
        if role == "engineer" and isinstance(engineer_id, int) and engineer_id > 0:
            engineer = get_engineer(engineer_id)
            if engineer and engineer["active"]:
                return {"role": "engineer", "engineer_id": engineer_id}
    except (ValueError, TypeError, KeyError, json.JSONDecodeError):
        return None
    return None


def init_db() -> None:
    with closing(connect_db()) as connection:
        connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS engineers (
                id INTEGER PRIMARY KEY,
                name TEXT NOT NULL,
                pin_hash TEXT NOT NULL,
                pin_salt TEXT NOT NULL,
                active INTEGER NOT NULL DEFAULT 1
            );
            CREATE TABLE IF NOT EXISTS gps_points (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                event_id TEXT UNIQUE,
                engineer_id INTEGER NOT NULL,
                lat REAL NOT NULL,
                lon REAL NOT NULL,
                accuracy REAL,
                status TEXT NOT NULL,
                ts TEXT NOT NULL,
                source TEXT NOT NULL DEFAULT 'live',
                FOREIGN KEY(engineer_id) REFERENCES engineers(id)
            );
            CREATE INDEX IF NOT EXISTS idx_points_engineer_time
                ON gps_points(engineer_id, ts);
            CREATE INDEX IF NOT EXISTS idx_points_source_time
                ON gps_points(source, ts);
            CREATE TABLE IF NOT EXISTS events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                event_id TEXT UNIQUE,
                engineer_id INTEGER NOT NULL,
                event_type TEXT NOT NULL,
                status TEXT NOT NULL,
                customer TEXT NOT NULL DEFAULT '',
                lat REAL,
                lon REAL,
                ts TEXT NOT NULL,
                source TEXT NOT NULL DEFAULT 'live',
                FOREIGN KEY(engineer_id) REFERENCES engineers(id)
            );
            CREATE INDEX IF NOT EXISTS idx_events_engineer_time
                ON events(engineer_id, ts);
            CREATE INDEX IF NOT EXISTS idx_events_source_time
                ON events(source, ts);
            """
        )
        count = connection.execute("SELECT COUNT(*) FROM engineers").fetchone()[0]
        if count == 0:
            for engineer in configured_engineers():
                pin_hash, pin_salt = hash_pin(engineer["pin"])
                connection.execute(
                    "INSERT INTO engineers(id,name,pin_hash,pin_salt,active) VALUES(?,?,?,?,1)",
                    (engineer["id"], engineer["name"], pin_hash, pin_salt),
                )
        connection.commit()


def get_engineers(active_only: bool = False) -> list[dict[str, Any]]:
    query = "SELECT id,name,active FROM engineers"
    if active_only:
        query += " WHERE active=1"
    query += " ORDER BY id"
    with closing(connect_db()) as connection:
        return [dict(row) for row in connection.execute(query).fetchall()]


def get_engineer(engineer_id: int) -> dict[str, Any] | None:
    with closing(connect_db()) as connection:
        row = connection.execute(
            "SELECT id,name,active FROM engineers WHERE id=?", (engineer_id,)
        ).fetchone()
    return dict(row) if row else None


def employee_ids_for_selection(selected_labels: list[str], options: dict[str, int]) -> list[int]:
    return [options[label] for label in selected_labels if label in options]


def authenticate_engineer(engineer_id: int, pin: str) -> bool:
    with closing(connect_db()) as connection:
        row = connection.execute(
            "SELECT pin_hash,pin_salt,active FROM engineers WHERE id=?", (engineer_id,)
        ).fetchone()
    return bool(row and row["active"] and verify_pin(pin, row["pin_hash"], row["pin_salt"]))


def update_engineer(engineer_id: int, name: str, pin: str | None, active: bool) -> None:
    name = name.strip()[:80]
    if not name:
        raise ValueError("Engineer name is required")
    with closing(connect_db()) as connection:
        duplicate = connection.execute(
            "SELECT 1 FROM engineers WHERE lower(name)=lower(?) AND id<>? LIMIT 1",
            (name, engineer_id),
        ).fetchone()
        if duplicate:
            raise ValueError("Each engineer must have a unique name")
        if pin:
            pin_hash, pin_salt = hash_pin(pin)
            connection.execute(
                "UPDATE engineers SET name=?,pin_hash=?,pin_salt=?,active=? WHERE id=?",
                (name, pin_hash, pin_salt, int(active), engineer_id),
            )
        else:
            connection.execute(
                "UPDATE engineers SET name=?,active=? WHERE id=?",
                (name, int(active), engineer_id),
            )
        connection.commit()


def latest_status(engineer_id: int, source: str = "live") -> str | None:
    with closing(connect_db()) as connection:
        row = connection.execute(
            "SELECT status FROM events WHERE engineer_id=? AND source=? ORDER BY ts DESC,id DESC LIMIT 1",
            (engineer_id, source),
        ).fetchone()
    return row["status"] if row else None


def process_gps_event(engineer_id: int, payload: Any) -> str | None:
    """Validate and persist one idempotent component event; return a UI message."""
    if not isinstance(payload, dict):
        return None
    event_id = str(payload.get("event_id", ""))[:100]
    event_type = str(payload.get("event_type", ""))
    if not event_id or event_type not in {"location", "transition"}:
        return None
    lat, lon = payload.get("lat"), payload.get("lon")
    try:
        lat = float(lat) if lat is not None else None
        lon = float(lon) if lon is not None else None
        accuracy = float(payload.get("accuracy")) if payload.get("accuracy") is not None else None
    except (TypeError, ValueError):
        return "GPS update was rejected: invalid coordinates."
    if (lat is None) != (lon is None):
        return "GPS update was rejected: incomplete coordinates."
    if lat is not None and (not -90 <= lat <= 90 or not -180 <= lon <= 180):
        return "GPS update was rejected: coordinates are out of range."

    timestamp = to_iso()
    customer = str(payload.get("customer", "")).strip()[:120]
    with closing(connect_db()) as connection:
        current_row = connection.execute(
            "SELECT status FROM events WHERE engineer_id=? AND source='live' ORDER BY ts DESC,id DESC LIMIT 1",
            (engineer_id,),
        ).fetchone()
        current = current_row["status"] if current_row else None
        if event_type == "location":
            status = current or "Off duty"
            try:
                connection.execute(
                    "INSERT OR IGNORE INTO gps_points(event_id,engineer_id,lat,lon,accuracy,status,ts,source) VALUES(?,?,?,?,?,?,?,'live')",
                    (event_id, engineer_id, lat, lon, accuracy, status, timestamp),
                )
            except sqlite3.IntegrityError:
                return None
        else:
            action = str(payload.get("action", ""))
            if action not in ACTION_STATUS or action not in ALLOWED_ACTIONS.get(current, set()):
                return "That status change is not available from the current state."
            status = ACTION_STATUS[action]
            event_type = action
            try:
                connection.execute(
                    "INSERT OR IGNORE INTO events(event_id,engineer_id,event_type,status,customer,lat,lon,ts,source) VALUES(?,?,?,?,?,?,?,?,'live')",
                    (event_id, engineer_id, event_type, status, customer, lat, lon, timestamp),
                )
                if lat is not None:
                    connection.execute(
                        "INSERT OR IGNORE INTO gps_points(event_id,engineer_id,lat,lon,accuracy,status,ts,source) VALUES(?,?,?,?,?,?,?,'live')",
                        (event_id, engineer_id, lat, lon, accuracy, status, timestamp),
                    )
            except sqlite3.IntegrityError:
                return None
        connection.commit()
    if event_type == "location":
        return None
    labels = {
        "start_shift": "Shift started; location sharing is on.",
        "reached": f"Arrival recorded{f' at {customer}' if customer else ''}.",
        "start_service": "Service started.",
        "finish_service": "Service completed; travel resumed.",
        "waiting": "Waiting / traffic status recorded.",
        "resume_travel": "Travel resumed.",
        "end_shift": "Shift ended; location sharing is off.",
    }
    return labels.get(event_type, "Status updated.")


def query_points(engineer_ids: list[int], start: str, end: str, source: str) -> list[dict[str, Any]]:
    if not engineer_ids:
        return []
    marks = ",".join("?" for _ in engineer_ids)
    with closing(connect_db()) as connection:
        rows = connection.execute(
            f"SELECT p.*,e.name FROM gps_points p JOIN engineers e ON e.id=p.engineer_id "
            f"WHERE p.engineer_id IN ({marks}) AND p.ts>=? AND p.ts<? AND p.source=? "
            "ORDER BY p.ts,p.id",
            (*engineer_ids, start, end, source),
        ).fetchall()
    return [dict(row) for row in rows]


def query_events(engineer_ids: list[int], start: str, end: str, source: str) -> list[dict[str, Any]]:
    if not engineer_ids:
        return []
    marks = ",".join("?" for _ in engineer_ids)
    results: list[dict[str, Any]] = []
    with closing(connect_db()) as connection:
        for engineer_id in engineer_ids:
            previous = connection.execute(
                f"SELECT v.*,e.name FROM events v JOIN engineers e ON e.id=v.engineer_id "
                "WHERE v.engineer_id=? AND v.ts<? AND v.source=? ORDER BY v.ts DESC,v.id DESC LIMIT 1",
                (engineer_id, start, source),
            ).fetchone()
            rows = connection.execute(
                f"SELECT v.*,e.name FROM events v JOIN engineers e ON e.id=v.engineer_id "
                "WHERE v.engineer_id=? AND v.ts>=? AND v.ts<? AND v.source=? ORDER BY v.ts,v.id",
                (engineer_id, start, end, source),
            ).fetchall()
            if previous:
                results.append(dict(previous))
            results.extend(dict(row) for row in rows)
    return sorted(results, key=lambda row: (row["ts"], row["id"]))


def latest_points(engineer_ids: list[int], source: str) -> dict[int, dict[str, Any]]:
    result = {}
    with closing(connect_db()) as connection:
        for engineer_id in engineer_ids:
            row = connection.execute(
                "SELECT p.*,e.name FROM gps_points p JOIN engineers e ON e.id=p.engineer_id "
                "WHERE p.engineer_id=? AND p.source=? ORDER BY p.ts DESC,p.id DESC LIMIT 1",
                (engineer_id, source),
            ).fetchone()
            if row:
                result[engineer_id] = dict(row)
    return result


def haversine_km(a: dict[str, Any], b: dict[str, Any]) -> float:
    radius = 6371.0
    lat1, lat2 = math.radians(a["lat"]), math.radians(b["lat"])
    dlat = lat2 - lat1
    dlon = math.radians(b["lon"] - a["lon"])
    h = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2
    return radius * 2 * math.asin(min(1.0, math.sqrt(h)))


def calculate_totals(
    engineers: list[dict[str, Any]],
    points: list[dict[str, Any]],
    events: list[dict[str, Any]],
    start: str,
    end: str,
    live: bool,
) -> dict[str, Any]:
    start_dt = datetime.fromisoformat(start)
    end_dt = min(datetime.fromisoformat(end), now_utc()) if live else datetime.fromisoformat(end)
    grouped_events: dict[int, list[dict[str, Any]]] = {e["id"]: [] for e in engineers}
    grouped_points: dict[int, list[dict[str, Any]]] = {e["id"]: [] for e in engineers}
    for event in events:
        grouped_events.setdefault(event["engineer_id"], []).append(event)
    for point in points:
        grouped_points.setdefault(point["engineer_id"], []).append(point)

    totals = {"travel_seconds": 0.0, "service_seconds": 0.0, "waiting_seconds": 0.0, "km": 0.0}
    per_engineer = {
        engineer["id"]: {"travel_seconds": 0.0, "service_seconds": 0.0, "waiting_seconds": 0.0, "km": 0.0}
        for engineer in engineers
    }
    visits: list[dict[str, Any]] = []
    latest = latest_points([e["id"] for e in engineers], "live") if live else {}
    statuses: dict[int, str] = {}

    for engineer in engineers:
        engineer_id = engineer["id"]
        samples = grouped_points.get(engineer_id, [])
        current_point = latest.get(engineer_id)
        if live:
            current_status = latest_status(engineer_id, "live") or (current_point["status"] if current_point else None)
            if current_status and current_status != "Off duty":
                age = (now_utc() - datetime.fromisoformat(current_point["ts"])).total_seconds() if current_point else STALE_AFTER_SECONDS + 1
                if age > STALE_AFTER_SECONDS:
                    current_status = "No signal"
            statuses[engineer_id] = current_status or "No updates"
        elif samples:
            statuses[engineer_id] = samples[-1]["status"]
        else:
            statuses[engineer_id] = "No updates"
        for index, point in enumerate(samples[1:], start=1):
            previous = samples[index - 1]
            gap = (datetime.fromisoformat(point["ts"]) - datetime.fromisoformat(previous["ts"])).total_seconds()
            if 0 < gap <= 120:
                distance = haversine_km(previous, point)
                totals["km"] += distance
                per_engineer[engineer_id]["km"] += distance

        timeline = grouped_events.get(engineer_id, [])
        for index, event in enumerate(timeline):
            event_at = datetime.fromisoformat(event["ts"])
            next_at = datetime.fromisoformat(timeline[index + 1]["ts"]) if index + 1 < len(timeline) else end_dt
            if event["event_type"] == "start_service":
                finished = next(
                    (candidate for candidate in timeline[index + 1 :] if candidate["event_type"] == "finish_service"),
                    None,
                )
                visit_end = datetime.fromisoformat(finished["ts"]) if finished else min(end_dt, now_utc())
                visits.append(
                    {
                        "Engineer": engineer["name"],
                        "Customer": event["customer"] or "Customer not named",
                        "Service started": local_stamp(event["ts"]),
                        "Duration": format_duration(max(0, int((visit_end - event_at).total_seconds()))),
                        "State": "Completed" if finished else "In progress",
                    }
                )
            interval_start = max(event_at, start_dt)
            interval_end = min(next_at, end_dt)
            if interval_end <= interval_start:
                continue
            seconds = (interval_end - interval_start).total_seconds()
            if live and index == len(timeline) - 1 and statuses.get(engineer_id) == "No signal":
                latest_point = latest.get(engineer_id)
                if latest_point:
                    point_at = datetime.fromisoformat(latest_point["ts"])
                    interval_end = min(interval_end, point_at + timedelta(seconds=STALE_AFTER_SECONDS))
                    seconds = max(0.0, (interval_end - interval_start).total_seconds())
            if event["status"] == "Travelling":
                totals["travel_seconds"] += seconds
                per_engineer[engineer_id]["travel_seconds"] += seconds
            elif event["status"] == "Service":
                totals["service_seconds"] += seconds
                per_engineer[engineer_id]["service_seconds"] += seconds
            elif event["status"] == "Waiting / traffic":
                totals["waiting_seconds"] += seconds
                per_engineer[engineer_id]["waiting_seconds"] += seconds
    return {**totals, "statuses": statuses, "visits": visits, "per_engineer": per_engineer}


def format_duration(seconds: int | float) -> str:
    minutes = max(0, int(seconds // 60))
    hours, minutes = divmod(minutes, 60)
    return f"{hours}h {minutes:02d}m" if hours else f"{minutes}m"


def create_csv(points: list[dict[str, Any]], events: list[dict[str, Any]]) -> bytes:
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(["record_type", "time_ist", "engineer_id", "engineer", "status", "customer", "latitude", "longitude", "accuracy_m", "source"])
    records = []
    records.extend((row["ts"], "GPS point", row) for row in points)
    records.extend((row["ts"], "Activity", row) for row in events if row.get("event_type") != "")
    for stamp, record_type, row in sorted(records, key=lambda item: (item[0], item[1])):
        writer.writerow(
            [
                record_type,
                local_stamp(stamp),
                row["engineer_id"],
                row["name"],
                row["status"],
                row.get("customer", ""),
                row.get("lat"),
                row.get("lon"),
                row.get("accuracy"),
                row.get("source", "live"),
            ]
        )
    return output.getvalue().encode("utf-8-sig")


def record_demo_run(engineer_ids: list[int]) -> None:
    if not engineer_ids:
        return
    now = now_utc()
    base_lat, base_lon = 12.9716, 77.5946
    with closing(connect_db()) as connection:
        for engineer_id in engineer_ids:
            name_row = connection.execute("SELECT name FROM engineers WHERE id=?", (engineer_id,)).fetchone()
            if not name_row:
                continue
            name = name_row["name"]
            phase_events = [
                ("start_shift", "Travelling", "", 0),
                ("reached", "Reached", f"Customer {engineer_id}-A", 5),
                ("start_service", "Service", f"Customer {engineer_id}-A", 7),
                ("finish_service", "Travelling", f"Customer {engineer_id}-A", 13),
                ("waiting", "Waiting / traffic", "", 15),
                ("resume_travel", "Travelling", "", 16),
                ("reached", "Reached", f"Customer {engineer_id}-B", 18),
            ]
            route = []
            for step in range(20):
                angle = step * 0.32 + engineer_id * 0.91
                lat = base_lat + 0.012 * math.sin(angle) + engineer_id * 0.002
                lon = base_lon + 0.016 * math.cos(angle) + engineer_id * 0.002
                route.append((lat, lon))
            for event_type, status, customer, minute in phase_events:
                lat, lon = route[min(minute, len(route) - 1)]
                stamp = to_iso(now - timedelta(minutes=20 - minute))
                connection.execute(
                    "INSERT INTO events(engineer_id,event_type,status,customer,lat,lon,ts,source) VALUES(?,?,?,?,?,?,?,'demo')",
                    (engineer_id, event_type, status, customer, lat, lon, stamp),
                )
            for step, (lat, lon) in enumerate(route):
                minute = step
                status = "Travelling"
                if 5 <= step < 7:
                    status = "Reached"
                elif 7 <= step < 13:
                    status = "Service"
                elif 14 <= step < 16:
                    status = "Waiting / traffic"
                elif 18 <= step:
                    status = "Reached"
                stamp = to_iso(now - timedelta(minutes=20 - minute))
                connection.execute(
                    "INSERT INTO gps_points(engineer_id,lat,lon,accuracy,status,ts,source) VALUES(?,?,?,18,?,?, 'demo')",
                    (engineer_id, lat, lon, status, stamp),
                )
        connection.commit()


def render_map(tracks: list[dict[str, Any]], selection_key: str, height: int = 620) -> None:
    routes: list[dict[str, Any]] = []
    markers: list[dict[str, Any]] = []
    coordinates: list[tuple[float, float]] = []

    def rgba(status: str) -> list[int]:
        color = STATUS_COLORS.get(status, "#64748b").lstrip("#")
        return [int(color[index : index + 2], 16) for index in (0, 2, 4)] + [235]

    for track in tracks:
        points = track.get("points", [])
        for point in points:
            coordinates.append((point["lat"], point["lon"]))
        for index in range(1, len(points)):
            previous, point = points[index - 1], points[index]
            try:
                gap_seconds = (
                    datetime.fromisoformat(point["ts_raw"])
                    - datetime.fromisoformat(previous["ts_raw"])
                ).total_seconds()
            except (KeyError, TypeError, ValueError):
                gap_seconds = 0
            segment_status = "No signal" if gap_seconds > 90 else point["status"]
            routes.append(
                {
                    "name": track["name"],
                    "status": segment_status,
                    "path": [[previous["lon"], previous["lat"]], [point["lon"], point["lat"]]],
                    "color": rgba(segment_status),
                }
            )
        marker = track.get("marker")
        if marker:
            coordinates.append((marker["lat"], marker["lon"]))
            markers.append(
                {
                    "name": track["name"],
                    "label": f"{track['name']} · {marker['status']}",
                    "status": marker["status"],
                    "lat": marker["lat"],
                    "lon": marker["lon"],
                    "updated_at": marker.get("ts", ""),
                    "age_seconds": marker.get("age_seconds", 0),
                    "color": rgba(marker["status"]),
                    "radius": 95,
                }
            )

    if coordinates:
        latitudes = [coordinate[0] for coordinate in coordinates]
        longitudes = [coordinate[1] for coordinate in coordinates]
        center_lat = (min(latitudes) + max(latitudes)) / 2
        center_lon = (min(longitudes) + max(longitudes)) / 2
        extent = max(max(latitudes) - min(latitudes), max(longitudes) - min(longitudes))
        zoom = 14 if extent < 0.01 else 13 if extent < 0.03 else 12 if extent < 0.08 else 10
    else:
        center_lat, center_lon, zoom = 12.9716, 77.5946, 11

    layers = []
    if routes:
        layers.append(
            pdk.Layer(
                "PathLayer",
                data=routes,
                id="engineer-routes",
                get_path="path",
                get_color="color",
                width_min_pixels=4,
                width_scale=1,
                pickable=True,
                auto_highlight=True,
            )
        )
    if markers:
        layers.extend(
            [
                pdk.Layer(
                    "ScatterplotLayer",
                    data=markers,
                    id="engineer-markers",
                    get_position="[lon, lat]",
                    get_fill_color="color",
                    get_line_color=[255, 255, 255, 255],
                    get_line_width=2,
                    get_radius="radius",
                    radius_min_pixels=8,
                    radius_max_pixels=18,
                    line_width_min_pixels=2,
                    stroked=True,
                    filled=True,
                    pickable=True,
                    auto_highlight=True,
                ),
                pdk.Layer(
                    "TextLayer",
                    data=markers,
                    id="engineer-labels",
                    get_position="[lon, lat]",
                    get_text="label",
                    get_color=[25, 38, 58, 255],
                    get_size=13,
                    get_pixel_offset=[0, -15],
                    get_alignment_baseline="bottom",
                    size_units="pixels",
                    size_min_pixels=11,
                    size_max_pixels=15,
                    pickable=False,
                ),
            ]
        )

    deck = pdk.Deck(
        layers=layers,
        initial_view_state=pdk.ViewState(
            latitude=center_lat,
            longitude=center_lon,
            zoom=zoom,
            pitch=0,
            bearing=0,
        ),
        map_style=None,
        tooltip={
            "html": "<b>{name}</b><br/>{status}<br/>{updated_at}<br/>{age_seconds}s since GPS update",
            "style": {"backgroundColor": "#17243b", "color": "white"},
        },
    )
    if not markers:
        st.info("No GPS records for this selection and date yet. The map is centered on Bengaluru.")
    map_key = hashlib.sha1(selection_key.encode("utf-8")).hexdigest()[:12]
    st.pydeck_chart(deck, height=height, width="stretch", key=f"fieldtrip_map_{map_key}")


def render_employee_tracker(engineer: dict[str, Any]) -> None:
    engineer_id = engineer["id"]
    source = "live"
    status = latest_status(engineer_id, source) or "Off duty"
    last = latest_points([engineer_id], source).get(engineer_id)
    result = GPS_COMPONENT(
        mode="engineer",
        engineer_id=engineer_id,
        engineer_name=engineer["name"],
        status=status,
        last_update=last["ts"] if last else "",
        stale_seconds=STALE_AFTER_SECONDS,
        key=f"gps_tracker_{engineer_id}",
        default=None,
    )
    message = process_gps_event(engineer_id, result)
    if message:
        st.toast(message, icon="📍")
    if isinstance(result, dict) and result.get("error"):
        st.error(str(result["error"]))


def render_metrics(engineers: list[dict[str, Any]], points: list[dict[str, Any]], events: list[dict[str, Any]], start: str, end: str, live: bool) -> dict[str, Any]:
    totals = calculate_totals(engineers, points, events, start, end, live)
    statuses = totals["statuses"]
    traveling = sum(status == "Travelling" for status in statuses.values())
    waiting = sum(status == "Waiting / traffic" for status in statuses.values())
    at_customer = sum(status in {"Reached", "Service"} for status in statuses.values())
    no_signal = sum(status in {"No signal", "No updates"} for status in statuses.values())
    cols = st.columns(6)
    metrics = [
        ("Engineers", len(engineers)),
        ("Travelling", traveling),
        ("At customer", at_customer),
        ("Waiting", waiting),
        ("No GPS update", no_signal),
        ("Recorded route", f"{totals['km']:.1f} km"),
    ]
    for column, (label, value) in zip(cols, metrics):
        column.metric(label, value)
    c1, c2, c3 = st.columns(3)
    c1.metric("Travel time", format_duration(totals["travel_seconds"]))
    c2.metric("Service time", format_duration(totals["service_seconds"]))
    c3.metric("Waiting time", format_duration(totals["waiting_seconds"]))
    return totals


def build_tracks(
    engineers: list[dict[str, Any]], points: list[dict[str, Any]], statuses: dict[int, str], live: bool
) -> list[dict[str, Any]]:
    grouped: dict[int, list[dict[str, Any]]] = {engineer["id"]: [] for engineer in engineers}
    for point in points:
        grouped.setdefault(point["engineer_id"], []).append(point)
    current = latest_points([e["id"] for e in engineers], "live" if live else "demo")
    tracks = []
    for engineer in engineers:
        engineer_id = engineer["id"]
        sample_rows = grouped.get(engineer_id, [])
        last = current.get(engineer_id) if live else (sample_rows[-1] if sample_rows else None)
        latest_status_value = statuses.get(engineer_id, "No updates")
        route_points = [
            {
                "lat": row["lat"],
                "lon": row["lon"],
                "status": row["status"],
                "ts": local_stamp(row["ts"]),
                "ts_raw": row["ts"],
                "accuracy": row.get("accuracy"),
            }
            for row in sample_rows
        ]
        marker = None
        if last:
            age = (now_utc() - datetime.fromisoformat(last["ts"])).total_seconds()
            marker_status = statuses.get(engineer_id, last["status"])
            if live and marker_status != "Off duty" and age > STALE_AFTER_SECONDS:
                marker_status = "No signal"
            latest_status_value = marker_status
            marker = {
                "lat": last["lat"],
                "lon": last["lon"],
                "status": marker_status,
                "ts": local_stamp(last["ts"]),
                "ts_raw": last["ts"],
                "age_seconds": max(0, int(age)),
            }
        tracks.append(
            {
                "id": engineer_id,
                "name": engineer["name"],
                "status": latest_status_value,
                "marker": marker,
                "points": route_points,
            }
        )
    return tracks


def render_activity(events: list[dict[str, Any]]) -> None:
    shown = [event for event in events if event.get("event_type")]
    if not shown:
        st.info("No activity recorded for this date and selection yet.")
        return
    for event in reversed(shown[-30:]):
        customer = f" · {event['customer']}" if event.get("customer") else ""
        color = STATUS_COLORS.get(event["status"], "#64748b")
        st.markdown(
            f"<div class='activity-row'><span class='status-dot' style='background:{color}'></span>"
            f"<b>{event['name']}</b> · {event['status']}{customer}"
            f"<span class='activity-time'>{local_stamp(event['ts'])}</span></div>",
            unsafe_allow_html=True,
        )


def dashboard_period(engineer_ids: list[int], selected_source: str, start_day: date, end_day: date) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], str, str]:
    start, end = date_bounds(start_day, end_day)
    points = query_points(engineer_ids, start, end, selected_source)
    events = query_events(engineer_ids, start, end, selected_source)
    engineers = [engineer for engineer in get_engineers(active_only=False) if engineer["id"] in engineer_ids]
    return engineers, points, events, start, end


def render_live_dashboard(engineer_ids: list[int], source: str, selected_names: tuple[str, ...]) -> None:
    today = datetime.now(IST).date()

    @st.fragment(run_every="10s")
    def dashboard_refresh() -> None:
        engineers, points, events, start, end = dashboard_period(engineer_ids, source, today, today)
        live = source == "live"
        visible_events = [event for event in events if start <= event["ts"] < end]
        if visible_events:
            notification_key = "last_live_event_" + "_".join(map(str, engineer_ids))
            newest_event = visible_events[-1]
            last_seen = st.session_state.get(notification_key)
            if last_seen is not None and newest_event["id"] > last_seen:
                st.toast(
                    f"{newest_event['name']} · {newest_event['status']}"
                    + (f" · {newest_event['customer']}" if newest_event["customer"] else ""),
                    icon="📍",
                )
            st.session_state[notification_key] = newest_event["id"]
        totals = render_metrics(engineers, points, events, start, end, live)
        tracks = build_tracks(engineers, points, totals["statuses"], live)
        disconnected = [track for track in tracks if track["status"] == "No signal"]
        if disconnected:
            names = ", ".join(track["name"] for track in disconnected)
            st.warning(f"No GPS heartbeat for more than {STALE_AFTER_SECONDS} seconds: {names}. Red markers show each last known location.")
        render_map(tracks, "|".join(selected_names), height=610)
        st.markdown("<div class='legend'>" + "".join(
            f"<span><i class='status-dot' style='background:{color}'></i>{status}</span>"
            for status, color in STATUS_COLORS.items()
        ) + "</div>", unsafe_allow_html=True)
        left, right = st.columns([1.15, 0.85])
        with left:
            st.subheader("Engineer status")
            cards = []
            for track in tracks:
                marker = track.get("marker") or {}
                stamp = marker.get("ts", "No GPS update")
                customer = ""
                latest_event = next((e for e in reversed(events) if e["engineer_id"] == track["id"] and e.get("customer")), None)
                if latest_event:
                    customer = f" · {latest_event['customer']}"
                durations = totals["per_engineer"].get(track["id"], {})
                duration_line = (
                    f"Travel {format_duration(durations.get('travel_seconds', 0))}"
                    f" · Service {format_duration(durations.get('service_seconds', 0))}"
                    f" · {durations.get('km', 0):.1f} km"
                )
                cards.append(
                    f"<div class='engineer-row'><span class='status-dot' style='background:{STATUS_COLORS.get(track['status'], '#64748b')}'></span>"
                    f"<b>{track['name']}</b><span class='engineer-status'>{track['status']}</span>"
                    f"<small>{stamp}{customer} · {duration_line}</small></div>"
                )
            st.markdown("".join(cards) if cards else "No engineers selected.", unsafe_allow_html=True)
        with right:
            st.subheader("Latest activity")
            render_activity(visible_events)

    dashboard_refresh()


def render_history(engineer_ids: list[int], source: str) -> None:
    st.header("Trip history")
    today = datetime.now(IST).date()
    c1, c2 = st.columns(2)
    start_day = c1.date_input("From", value=today - timedelta(days=1), max_value=today, key="history_from")
    end_day = c2.date_input("To", value=today, min_value=start_day, max_value=today, key="history_to")
    engineers, points, events, start, end = dashboard_period(engineer_ids, source, start_day, end_day)
    totals = render_metrics(engineers, points, events, start, end, False)
    tracks = build_tracks(engineers, points, totals["statuses"], False)
    render_map(tracks, f"history:{source}:{start}:{end}:" + ",".join(map(str, engineer_ids)), height=610)
    st.subheader("Customer visits")
    if totals["visits"]:
        st.dataframe(totals["visits"], use_container_width=True, hide_index=True)
    else:
        st.info("No service visits recorded in this date range.")
    st.subheader("Activity history")
    render_activity([event for event in events if start <= event["ts"] < end])
    export_events = [event for event in events if start <= event["ts"] < end]
    csv_bytes = create_csv(points, export_events)
    st.download_button(
        "Download selected engineers’ records (CSV)",
        data=csv_bytes,
        file_name=f"fieldtrip-{start_day.isoformat()}-to-{end_day.isoformat()}.csv",
        mime="text/csv",
        disabled=not engineer_ids,
        use_container_width=True,
    )


def render_team_management() -> None:
    st.header("Team and access")
    st.caption("Engineer IDs stay stable when you change a name. PINs are stored as salted hashes in the local database.")
    for engineer in get_engineers(active_only=False):
        with st.form(f"engineer_{engineer['id']}"):
            cols = st.columns([0.7, 1.3, 1.0, 0.8, 0.65])
            cols[0].text(f"ID {engineer['id']}")
            name = cols[1].text_input("Name", value=engineer["name"], key=f"name_{engineer['id']}")
            pin = cols[2].text_input("New PIN (optional)", type="password", key=f"pin_{engineer['id']}")
            active = cols[3].checkbox("Active", value=bool(engineer["active"]), key=f"active_{engineer['id']}")
            submitted = cols[4].form_submit_button("Save", use_container_width=True)
            if submitted:
                if pin and len(pin) < 8:
                    st.error("Use an access PIN of at least eight characters for online deployments.")
                else:
                    try:
                        update_engineer(engineer["id"], name, pin or None, active)
                    except ValueError as error:
                        st.error(str(error))
                    else:
                        st.success(f"Updated {name}.")
                        st.rerun()


def render_engineer_page(engineer: dict[str, Any]) -> None:
    st.header(f"Good day, {engineer['name']}")
    st.write("Start location sharing when you leave. Update your status at each customer stop.")
    st.info("GPS works on localhost or an HTTPS site. Keep this page open during the shift; background browser tracking can pause on mobile.")
    render_employee_tracker(engineer)
    current = latest_status(engineer["id"], "live") or "Off duty"
    st.caption(f"Current status: **{current}** · Updates are saved to the SQLite database on this server.")
    today = datetime.now(IST).date()
    start, end = date_bounds(today, today)
    _, _, events, _, _ = dashboard_period([engineer["id"]], "live", today, today)
    totals = calculate_totals([engineer], query_points([engineer["id"]], start, end, "live"), events, start, end, True)
    c1, c2, c3 = st.columns(3)
    c1.metric("Travel today", format_duration(totals["travel_seconds"]))
    c2.metric("Service today", format_duration(totals["service_seconds"]))
    c3.metric("Visits", len(totals["visits"]))
    if totals["visits"]:
        st.dataframe(totals["visits"], use_container_width=True, hide_index=True)


def render_login() -> None:
    st.title("FieldTripTracker")
    st.subheader("Sign in to your field team")
    st.caption("Live location is visible to operations after an engineer starts a shift.")
    if not security_configuration_ready():
        st.error("Set a private admin password and engineer PINs before using this app.")
        st.markdown("Copy `.streamlit/secrets.toml.example` to `.streamlit/secrets.toml`, replace every placeholder with private values, and restart the app. For Streamlit Community Cloud, paste those values into the app’s Secrets settings.")
        return
    role = st.radio("Continue as", ["Operations admin", "Service engineer"], horizontal=True, key="login_role")
    engineers = get_engineers(active_only=True)
    with st.form("login_form"):
        if role == "Operations admin":
            password = st.text_input("Admin password", type="password", key="login_admin_password")
            engineer_id = None
            pin = ""
        else:
            labels = {f"{row['name']} · ID {row['id']}": row["id"] for row in engineers}
            label = st.selectbox("Your name", list(labels), key="login_engineer") if labels else None
            engineer_id = labels.get(label) if label else None
            pin = st.text_input("Access PIN", type="password", key="login_engineer_pin")
            password = ""
        submitted = st.form_submit_button("Sign in", type="primary", use_container_width=True)
    if submitted:
        admin_password = str(secret_value("admin_password", os.environ.get("FIELDTRIP_ADMIN_PASSWORD", "")))
        if role == "Operations admin" and hmac.compare_digest(password, admin_password):
            st.session_state.auth_role = "admin"
            st.session_state.engineer_id = None
            st.session_state._auth_signed_out = False
            st.session_state._auth_cookie_command = {"id": secrets.token_urlsafe(12), "token": create_auth_token("admin")}
            st.rerun()
        elif role == "Service engineer" and engineer_id and authenticate_engineer(engineer_id, pin):
            st.session_state.auth_role = "engineer"
            st.session_state.engineer_id = engineer_id
            st.session_state._auth_signed_out = False
            st.session_state._auth_cookie_command = {
                "id": secrets.token_urlsafe(12),
                "token": create_auth_token("engineer", int(engineer_id)),
            }
            st.rerun()
        else:
            st.error("Sign-in failed. Check the password or PIN and try again.")


def apply_styles() -> None:
    st.markdown(
        """
        <style>
        .block-container{padding-top:1.5rem;padding-bottom:2.5rem;max-width:1500px}
        h1,h2,h3{letter-spacing:-.025em}
        [data-testid="stMetric"]{background:#fff;border:1px solid #e6eaf0;padding:14px 16px;border-radius:14px;box-shadow:0 2px 10px #182c4a0a}
        .engineer-row{display:grid;grid-template-columns:14px minmax(100px,1fr) auto;gap:8px;align-items:center;padding:13px 4px;border-bottom:1px solid #edf0f4}
        .engineer-row small{grid-column:2/4;color:#68758a;font-size:12px}
        .engineer-status{color:#657187;font-size:13px}
        .status-dot{display:inline-block;width:10px;height:10px;border-radius:50%;margin-right:7px;flex:none}
        .activity-row{padding:10px 2px;border-bottom:1px solid #edf0f4;font-size:13px;line-height:1.45}
        .activity-time{display:block;padding-left:18px;color:#758196;font-size:11px;margin-top:3px}
        .legend{display:flex;flex-wrap:wrap;gap:14px;margin:8px 0 16px;color:#596579;font-size:12px}
        </style>
        """,
        unsafe_allow_html=True,
    )


def main() -> None:
    st.set_page_config(page_title="FieldTripTracker", page_icon="🧭", layout="wide", initial_sidebar_state="expanded")
    init_db()
    apply_styles()

    if "auth_role" not in st.session_state:
        cookie_token = st.context.cookies.get(AUTH_COOKIE_NAME, "")
        restored = verify_auth_token(cookie_token)
        st.session_state.auth_role = restored["role"] if restored else None
        st.session_state.engineer_id = restored["engineer_id"] if restored else None
        st.session_state._auth_signed_out = False
    cookie_command = st.session_state.get("_auth_cookie_command")
    cookie_result = AUTH_COOKIE_COMPONENT(
        mode="auth_cookie",
        token=cookie_command["token"] if cookie_command else None,
        command_id=cookie_command["id"] if cookie_command else None,
        key="fieldtrip_auth_cookie",
        default=None,
    )
    if cookie_command and isinstance(cookie_result, dict) and cookie_result.get("ack") == cookie_command["id"]:
        st.session_state._auth_cookie_command = None
    if not st.session_state.auth_role:
        render_login()
        return

    with st.sidebar:
        st.markdown("## 🧭 FieldTripTracker")
        st.caption("Field service operations")
        st.divider()
        if st.session_state.auth_role == "admin":
            page = st.radio("Workspace", ["Live operations", "Trip history", "Team and access", "Demo routes"], label_visibility="collapsed", key="workspace")
        else:
            page = "Engineer check-in"
        st.divider()
        if st.button("Sign out", use_container_width=True, key="logout"):
            st.session_state.auth_role = None
            st.session_state.engineer_id = None
            st.session_state._auth_signed_out = True
            st.session_state._auth_cookie_command = {"id": secrets.token_urlsafe(12), "token": ""}
            st.rerun()
        st.caption("Location collection is active only after an engineer starts a shift.")

    if st.session_state.auth_role == "admin":
        for warning in security_configuration_warnings():
            st.warning(warning)

    if st.session_state.auth_role == "engineer":
        engineer = get_engineer(int(st.session_state.engineer_id))
        if not engineer or not engineer["active"]:
            st.session_state.auth_role = None
            st.rerun()
        render_engineer_page(engineer)
        return

    if page == "Team and access":
        st.title("Team and access")
        render_team_management()
        return
    if page == "Demo routes":
        st.title("A sample day on the map")
        st.write("Generate clearly labelled synthetic trips for a customer walkthrough. These rows use the separate `demo` source and do not mix with live GPS records.")
        engineers = get_engineers(active_only=True)
        engineer_options = {f"{e['name']} · ID {e['id']}": e["id"] for e in engineers}
        selected_labels = st.multiselect("Include engineers", list(engineer_options), default=list(engineer_options))
        selected_ids = employee_ids_for_selection(selected_labels, engineer_options)
        if st.button("Generate sample trips", type="primary", disabled=not selected_ids):
            record_demo_run(selected_ids)
            st.success("Sample routes were added to the demo history.")
        if selected_ids:
            today = datetime.now(IST).date()
            chosen = [e for e in engineers if e["id"] in selected_ids]
            demo_engineers, demo_points, demo_events, start, end = dashboard_period(selected_ids, "demo", today, today)
            totals = render_metrics(demo_engineers, demo_points, demo_events, start, end, False)
            render_map(build_tracks(demo_engineers, demo_points, totals["statuses"], False), "demo:" + ",".join(map(str, selected_ids)))
        return

    st.title("Live operations" if page == "Live operations" else "Trip history")
    st.caption("Track engineer check-ins, customer visits, travel time and route history.")
    all_engineers = get_engineers(active_only=True)
    if not all_engineers:
        st.warning("No active engineers are configured.")
        return
    source = "live"
    if page == "Trip history":
        source_label = st.radio("Record source", ["Live tracking", "Sample demo"], horizontal=True)
        source = "live" if source_label == "Live tracking" else "demo"
    engineer_options = {f"{row['name']} · ID {row['id']}": row["id"] for row in all_engineers}
    selected_labels = st.multiselect(
        "Engineers on map",
        list(engineer_options),
        default=list(engineer_options),
        help="Choose one or more engineers. The map, counts, activity, history and CSV follow this selection.",
        key=f"engineer_filter_{page}_{source}",
    )
    selected_ids = employee_ids_for_selection(selected_labels, engineer_options)
    if not selected_ids:
        st.info("Select at least one engineer to view locations and records. CSV can be exported only for selected engineers.")
        if page == "Trip history":
            st.download_button("Download empty CSV", data=create_csv([], []), file_name="fieldtrip-empty.csv", mime="text/csv", disabled=True)
        return
    if page == "Live operations":
        render_live_dashboard(selected_ids, source, tuple(selected_labels))
    else:
        render_history(selected_ids, source)


init_db()

if __name__ == "__main__":
    main()
