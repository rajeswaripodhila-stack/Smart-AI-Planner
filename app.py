import json
import os
import re
import secrets
from datetime import datetime, timedelta
from functools import wraps
from pathlib import Path

from dotenv import load_dotenv
from flask import (
    Flask,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    send_from_directory,
    session,
    url_for,
)
from flask_cors import CORS
from werkzeug.security import check_password_hash, generate_password_hash

# ---------------------------------------------------------------------------
# 1. Load environment variables (.env sits beside app.py; never exposed to UI)
# ---------------------------------------------------------------------------
BASE_DIR = Path(__file__).resolve().parent
ENV_FILE = BASE_DIR / ".env"
load_dotenv(ENV_FILE, override=False)

from backend.db import get_db, get_db_status, init_db
from backend.services.ai_service import (
    ExternalServiceError,
    ServiceConfigError,
    answer_voice_query,
    auto_categorize_task,
    generate_ai_itinerary,
    generate_checklist_for_trip,
    generate_smart_recommendations,
)
from backend.services.maps_service import (
    get_basic_coordinates_summary,
    get_route_and_places,
)
from backend.services.weather_service import get_weather_for_destination

FRONTEND_DIST = BASE_DIR / "frontend" / "dist"
STATIC_DIR = BASE_DIR / "static"

# ---------------------------------------------------------------------------
# 2. App configuration & security hardening
# ---------------------------------------------------------------------------
app = Flask(
    __name__,
    template_folder=str(BASE_DIR / "templates"),
    static_folder=str(STATIC_DIR),
    static_url_path="/static",
)

secret_key = os.environ.get("FLASK_SECRET_KEY", "").strip()
if not secret_key or secret_key == "replace-with-a-strong-random-secret-key":
    secret_key = secrets.token_hex(32)
    app.logger.warning("FLASK_SECRET_KEY not set in .env; generated ephemeral secret for this run.")

app.config.update(
    SECRET_KEY=secret_key,
    MAX_CONTENT_LENGTH=2 * 1024 * 1024,  # 2 MB
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=os.environ.get("SESSION_COOKIE_SECURE", "false").lower() == "true",
    PERMANENT_SESSION_LIFETIME=timedelta(days=7),
)

raw_origins = os.environ.get(
    "CORS_ORIGINS",
    "http://localhost:5173,http://127.0.0.1:5173,http://localhost:5000,http://127.0.0.1:5000",
)
allowed_origins = [o.strip() for o in raw_origins.split(",") if o.strip()]
CORS(app, supports_credentials=True, resources={r"/api/*": {"origins": allowed_origins}})

init_db()

# ---------------------------------------------------------------------------
# 3. Validation & serialization helpers
# ---------------------------------------------------------------------------
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
VALID_STYLES = {"Budget", "Balanced", "Luxury"}
VALID_TRIP_STATUSES = {"Planned", "Ongoing", "Completed"}
VALID_TASK_PRIORITIES = {"High", "Medium", "Low"}
VALID_TASK_STATUSES = {"Pending", "Completed"}
VALID_LANGUAGES = {"en-IN", "te-IN"}
VALID_CATEGORIES = {
    "Booking",
    "Transport",
    "Packing",
    "Documents",
    "Budget",
    "Food",
    "Sightseeing",
    "General",
}


def _safe_json_loads(raw, fallback):
    if raw is None or raw == "":
        return fallback
    if isinstance(raw, (dict, list)):
        return raw
    try:
        return json.loads(raw)
    except (ValueError, TypeError):
        return fallback


def _serialize_user(row: dict) -> dict:
    return {
        "id": row["id"],
        "name": row["full_name"],
        "full_name": row["full_name"],
        "email": row["email"],
        "preferred_language": row.get("preferred_language") or "en-IN",
    }


def _serialize_trip(row: dict) -> dict:
    interests_raw = row.get("interests") or ""
    interests_list = (
        [i.strip() for i in interests_raw.split(",") if i.strip()]
        if isinstance(interests_raw, str)
        else list(interests_raw)
    )
    return {
        "id": row["id"],
        "user_id": row.get("user_id"),
        "title": row["title"],
        "start_location": row["start_location"],
        "destination": row["destination"],
        "start_date": row["start_date"],
        "end_date": row["end_date"],
        "days": row["days"],
        "travelers": row["travelers"],
        "total_budget": row["total_budget"],
        "travel_style": row.get("travel_style") or "Balanced",
        "interests": interests_list,
        "status": row.get("status") or "Planned",
        "itinerary": _safe_json_loads(row.get("itinerary_json"), {}),
        "budget_breakdown": _safe_json_loads(row.get("budget_breakdown_json"), {}),
        "weather": _safe_json_loads(row.get("weather_json"), None),
        "route_info": _safe_json_loads(row.get("route_info_json"), None),
        "notes": row.get("notes") or "",
        "created_at": str(row.get("created_at") or ""),
        "updated_at": str(row.get("updated_at") or ""),
    }


def _serialize_task(row: dict) -> dict:
    return {
        "id": row["id"],
        "user_id": row["user_id"],
        "trip_id": row.get("trip_id"),
        "trip_destination": row.get("trip_destination") or "",
        "title": row["title"],
        "description": row.get("description") or "",
        "category": row.get("category") or "General",
        "priority": row.get("priority") or "Medium",
        "status": row.get("status") or "Pending",
        "due_date": row.get("due_date") or "",
        "reminder_time": row.get("reminder_time") or "",
        "created_at": str(row.get("created_at") or ""),
        "updated_at": str(row.get("updated_at") or ""),
    }


def _parse_int(value, default=None):
    try:
        return int(value)
    except (ValueError, TypeError):
        return default


def _parse_date(date_str: str):
    if not date_str or not DATE_RE.match(date_str.strip()):
        return None
    try:
        return datetime.strptime(date_str.strip(), "%Y-%m-%d").date()
    except ValueError:
        return None


def _current_user_id():
    return session.get("user_id")


def login_required_api(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if not _current_user_id():
            return jsonify({"error": "Authentication required. Please sign in to continue.", "code": "UNAUTHORIZED"}), 401
        return fn(*args, **kwargs)

    return wrapper


@app.after_request
def add_security_headers(response):
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    return response


@app.errorhandler(404)
def handle_404(err):
    if request.path.startswith("/api/"):
        return jsonify({"error": "API endpoint not found."}), 404
    if (FRONTEND_DIST / "index.html").exists():
        return send_from_directory(FRONTEND_DIST, "index.html")
    return "Not Found", 404


@app.errorhandler(405)
def handle_405(err):
    if request.path.startswith("/api/"):
        return jsonify({"error": "HTTP method not allowed for this endpoint."}), 405
    return "Method Not Allowed", 405


@app.errorhandler(413)
def handle_413(err):
    return jsonify({"error": "Request payload is too large (max 2 MB)."}), 413


@app.errorhandler(500)
def handle_500(err):
    app.logger.exception("Unhandled server error")
    if request.path.startswith("/api/"):
        return jsonify({"error": "An internal server error occurred."}), 500
    return "Internal Server Error", 500


# ---------------------------------------------------------------------------
# 4. Health & status
# ---------------------------------------------------------------------------
@app.route("/api/health", methods=["GET"])
def api_health():
    db = get_db()
    try:
        db.fetchone("SELECT 1 AS ok")
    finally:
        db.close()

    status = get_db_status()
    return jsonify({
        "status": "healthy",
        "backend": "Flask",
        "database": status,
        "integrations": {
            "gemini_configured": bool(os.environ.get("GEMINI_API_KEY", "").strip()),
            "gemini_model": os.environ.get("GEMINI_MODEL", "gemini-2.5-flash").strip() or "gemini-2.5-flash",
            "google_maps_configured": bool(os.environ.get("GOOGLE_MAPS_API_KEY", "").strip()),
            "openweather_configured": bool(os.environ.get("OPENWEATHER_API_KEY", "").strip()),
        },
    })


# ---------------------------------------------------------------------------
# 5. Authentication endpoints
# ---------------------------------------------------------------------------
@app.route("/api/auth/me", methods=["GET"])
def api_auth_me():
    uid = _current_user_id()
    if not uid:
        return jsonify({"user": None})
    db = get_db()
    try:
        row = db.fetchone(
            "SELECT id, full_name, email, preferred_language FROM users WHERE id = ?",
            (uid,),
        )
    finally:
        db.close()
    if not row:
        session.clear()
        return jsonify({"user": None})
    return jsonify({"user": _serialize_user(row)})


@app.route("/api/auth/register", methods=["POST"])
def api_auth_register():
    data = request.get_json(silent=True) or {}
    full_name = str(data.get("full_name") or data.get("name") or "").strip()
    email = str(data.get("email") or "").strip().lower()
    password = str(data.get("password") or "")
    preferred_language = str(data.get("preferred_language") or "en-IN").strip()

    if len(full_name) < 2 or len(full_name) > 120:
        return jsonify({"error": "Full name must be between 2 and 120 characters."}), 400
    if not EMAIL_RE.match(email) or len(email) > 190:
        return jsonify({"error": "Please enter a valid email address."}), 400
    if len(password) < 6 or len(password) > 128:
        return jsonify({"error": "Password must be between 6 and 128 characters."}), 400
    if preferred_language not in VALID_LANGUAGES:
        preferred_language = "en-IN"

    db = get_db()
    try:
        existing = db.fetchone("SELECT id FROM users WHERE email = ?", (email,))
        if existing:
            return jsonify({"error": "An account with this email already exists."}), 409

        user_id = db.execute(
            "INSERT INTO users (full_name, email, password_hash, preferred_language) VALUES (?, ?, ?, ?)",
            (full_name, email, generate_password_hash(password), preferred_language),
        )
        db.commit()
        user_row = db.fetchone(
            "SELECT id, full_name, email, preferred_language FROM users WHERE id = ?",
            (user_id,),
        )
    finally:
        db.close()

    session.permanent = True
    session["user_id"] = user_id
    session["user_name"] = full_name
    return jsonify({"user": _serialize_user(user_row), "message": "Account created successfully."}), 201


@app.route("/api/auth/login", methods=["POST"])
def api_auth_login():
    data = request.get_json(silent=True) or {}
    email = str(data.get("email") or "").strip().lower()
    password = str(data.get("password") or "")

    if not email or not password:
        return jsonify({"error": "Email and password are required."}), 400

    db = get_db()
    try:
        row = db.fetchone(
            "SELECT id, full_name, email, password_hash, preferred_language FROM users WHERE email = ?",
            (email,),
        )
    finally:
        db.close()

    if not row or not check_password_hash(row["password_hash"], password):
        return jsonify({"error": "Invalid email or password."}), 401

    session.permanent = True
    session["user_id"] = row["id"]
    session["user_name"] = row["full_name"]
    return jsonify({"user": _serialize_user(row), "message": f"Welcome back, {row['full_name']}!"})


@app.route("/api/auth/logout", methods=["POST"])
def api_auth_logout():
    session.clear()
    return jsonify({"message": "Logged out successfully."})


@app.route("/api/auth/profile", methods=["PUT"])
@login_required_api
def api_auth_profile():
    data = request.get_json(silent=True) or {}
    uid = _current_user_id()
    full_name = str(data.get("full_name") or "").strip()
    preferred_language = str(data.get("preferred_language") or "en-IN").strip()

    if len(full_name) < 2 or len(full_name) > 120:
        return jsonify({"error": "Full name must be between 2 and 120 characters."}), 400
    if preferred_language not in VALID_LANGUAGES:
        return jsonify({"error": "Unsupported language preference."}), 400

    db = get_db()
    try:
        db.execute(
            "UPDATE users SET full_name = ?, preferred_language = ? WHERE id = ?",
            (full_name, preferred_language, uid),
        )
        db.commit()
        row = db.fetchone(
            "SELECT id, full_name, email, preferred_language FROM users WHERE id = ?",
            (uid,),
        )
    finally:
        db.close()

    session["user_name"] = full_name
    return jsonify({"user": _serialize_user(row), "message": "Profile updated."})


# ---------------------------------------------------------------------------
# 6. Catalog endpoints (Destinations & Hidden Gems)
# ---------------------------------------------------------------------------
@app.route("/api/destinations", methods=["GET"])
def api_destinations():
    q = (request.args.get("q") or "").strip().lower()
    category = (request.args.get("category") or "").strip().lower()

    db = get_db()
    try:
        clauses = []
        params = []
        if q:
            like_q = f"%{q}%"
            clauses.append("(LOWER(name) LIKE ? OR LOWER(state_or_country) LIKE ? OR LOWER(category) LIKE ? OR LOWER(description) LIKE ?)")
            params.extend([like_q, like_q, like_q, like_q])
        if category and category != "all":
            clauses.append("LOWER(category) LIKE ?")
            params.append(f"%{category}%")

        sql = "SELECT * FROM destinations"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY id ASC"
        rows = db.fetchall(sql, tuple(params))
    finally:
        db.close()

    return jsonify(rows)


@app.route("/api/hidden-gems", methods=["GET"])
def api_hidden_gems():
    q = (request.args.get("q") or "").strip().lower()
    category = (request.args.get("category") or "").strip().lower()
    interest = (request.args.get("interest") or "").strip().lower()

    db = get_db()
    try:
        clauses = []
        params = []
        if q:
            like_q = f"%{q}%"
            clauses.append(
                "(LOWER(name) LIKE ? OR LOWER(location) LIKE ? OR LOWER(category) LIKE ? OR LOWER(highlight) LIKE ? OR LOWER(nearby_attractions) LIKE ?)"
            )
            params.extend([like_q, like_q, like_q, like_q, like_q])
        if category and category != "all":
            clauses.append("LOWER(category) LIKE ?")
            params.append(f"%{category}%")
        if interest and interest != "all":
            clauses.append("LOWER(interests) LIKE ?")
            params.append(f"%{interest}%")

        sql = "SELECT * FROM hidden_gems"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY id ASC"
        rows = db.fetchall(sql, tuple(params))
    finally:
        db.close()

    return jsonify(rows)


# ---------------------------------------------------------------------------
# 7. Weather & Maps endpoints
# ---------------------------------------------------------------------------
@app.route("/api/weather", methods=["GET"])
def api_weather():
    destination = (request.args.get("destination") or "").strip()
    lat_raw = request.args.get("lat")
    lon_raw = request.args.get("lon")

    if not destination and (lat_raw is None or lon_raw is None):
        return jsonify({"error": "Provide a destination name or lat/lon coordinates."}), 400

    lat = lon = None
    if lat_raw is not None and lon_raw is not None and lat_raw != "" and lon_raw != "":
        try:
            lat = float(lat_raw)
            lon = float(lon_raw)
        except ValueError:
            return jsonify({"error": "Latitude and longitude must be valid numbers."}), 400

    try:
        weather = get_weather_for_destination(destination or "Destination", lat=lat, lon=lon)
        return jsonify(weather)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except ExternalServiceError as exc:
        return jsonify({"error": str(exc)}), 502
    except Exception:
        app.logger.exception("Weather fetch failed")
        return jsonify({"error": "Unable to fetch live weather right now."}), 502


@app.route("/api/maps/route", methods=["GET"])
def api_maps_route():
    origin = (request.args.get("origin") or "").strip()
    destination = (request.args.get("destination") or "").strip()
    if not origin or not destination:
        return jsonify({"error": "Both origin and destination are required."}), 400

    try:
        return jsonify(get_route_and_places(origin, destination))
    except ServiceConfigError:
        return jsonify(get_basic_coordinates_summary(origin, destination))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except ExternalServiceError as exc:
        return jsonify({"error": str(exc)}), 502


# ---------------------------------------------------------------------------
# 8. AI Trip Generation & Trips CRUD
# ---------------------------------------------------------------------------
@app.route("/api/trips/generate", methods=["POST"])
@app.route("/api/generate-trip", methods=["POST"])
@app.route("/api/generate-itinerary", methods=["POST"])
def api_trips_generate():
    data = request.get_json(silent=True) or {}

    start_location = str(data.get("start_location") or data.get("source") or data.get("from") or "").strip()
    destination = str(data.get("destination") or "").strip()
    travel_style = str(data.get("travel_style") or "Balanced").strip().title()
    raw_interests = data.get("interests", [])
    if isinstance(raw_interests, str):
        interests = [x.strip() for x in raw_interests.split(",") if x.strip()]
    elif isinstance(raw_interests, list):
        interests = [str(x).strip() for x in raw_interests if str(x).strip()]
    else:
        interests = []

    if not destination:
        return jsonify({"error": "Please enter a destination."}), 400
    if not start_location:
        start_location = "Hyderabad"
    if travel_style not in VALID_STYLES:
        travel_style = "Balanced"

    travelers = _parse_int(data.get("travelers"), 1)
    total_budget = _parse_int(data.get("total_budget") if data.get("total_budget") is not None else data.get("budget"), 0)

    if travelers is None or travelers < 1 or travelers > 30:
        return jsonify({"error": "Travelers must be between 1 and 30."}), 400
    if total_budget is None or total_budget < 500 or total_budget > 10_000_000:
        return jsonify({"error": "Total budget must be between ₹500 and ₹1,00,00,000."}), 400

    start_date_str = str(data.get("start_date") or "").strip()
    end_date_str = str(data.get("end_date") or "").strip()
    days_override = _parse_int(data.get("days") or data.get("duration"), None)

    start_dt = _parse_date(start_date_str)
    end_dt = _parse_date(end_date_str)

    if start_dt and end_dt:
        if end_dt < start_dt:
            return jsonify({"error": "End date cannot be earlier than start date."}), 400
        days = (end_dt - start_dt).days + 1
    elif days_override:
        days = days_override
        start_dt = datetime.now().date() + timedelta(days=7)
        end_dt = start_dt + timedelta(days=max(0, days - 1))
        start_date_str = start_dt.isoformat()
        end_date_str = end_dt.isoformat()
    else:
        days = 3
        start_dt = datetime.now().date() + timedelta(days=7)
        end_dt = start_dt + timedelta(days=2)
        start_date_str = start_dt.isoformat()
        end_date_str = end_dt.isoformat()

    if days < 1 or days > 30:
        return jsonify({"error": "Trip duration must be between 1 and 30 days."}), 400

    # Gather live weather & route context (non-blocking if external API is unreachable)
    weather = None
    try:
        weather = get_weather_for_destination(destination)
    except Exception:
        weather = None

    route_info = None
    if os.environ.get("GOOGLE_MAPS_API_KEY", "").strip():
        try:
            route_info = get_route_and_places(start_location, destination)
        except Exception:
            route_info = get_basic_coordinates_summary(start_location, destination)
    else:
        route_info = get_basic_coordinates_summary(start_location, destination)

    itinerary = generate_ai_itinerary(
        start_location=start_location,
        destination=destination,
        start_date=start_date_str,
        end_date=end_date_str,
        days=days,
        travelers=travelers,
        total_budget=total_budget,
        travel_style=travel_style,
        interests=interests,
        weather_summary=weather,
        route_summary=route_info,
    )

    meta = {
        "title": f"{days}-Day {travel_style} Trip to {destination}",
        "start_location": start_location,
        "destination": destination,
        "start_date": start_date_str,
        "end_date": end_date_str,
        "days": days,
        "travelers": travelers,
        "total_budget": total_budget,
        "travel_style": travel_style,
        "interests": interests,
        "status": "Planned",
    }

    return jsonify({
        "success": True,
        "meta": meta,
        "itinerary": itinerary,
        "weather": weather,
        "route_info": route_info,
    })


@app.route("/api/trips", methods=["GET"])
@login_required_api
def api_trips_list():
    uid = _current_user_id()
    q = (request.args.get("q") or "").strip().lower()
    status_filter = (request.args.get("status") or "").strip().title()
    sort_by = (request.args.get("sort") or "newest").strip().lower()

    order_map = {
        "newest": "id DESC",
        "oldest": "id ASC",
        "date_asc": "start_date ASC, id DESC",
        "date_desc": "start_date DESC, id DESC",
        "budget_high": "total_budget DESC",
        "budget_low": "total_budget ASC",
    }
    order_sql = order_map.get(sort_by, "id DESC")

    clauses = ["user_id = ?"]
    params = [uid]
    if q:
        like_q = f"%{q}%"
        clauses.append("(LOWER(title) LIKE ? OR LOWER(destination) LIKE ? OR LOWER(start_location) LIKE ? OR LOWER(notes) LIKE ?)")
        params.extend([like_q, like_q, like_q, like_q])
    if status_filter in VALID_TRIP_STATUSES:
        clauses.append("status = ?")
        params.append(status_filter)

    db = get_db()
    try:
        rows = db.fetchall(
            f"SELECT * FROM trips WHERE {' AND '.join(clauses)} ORDER BY {order_sql}",
            tuple(params),
        )
    finally:
        db.close()

    return jsonify([_serialize_trip(r) for r in rows])


@app.route("/api/trips", methods=["POST"])
@login_required_api
def api_trips_create():
    uid = _current_user_id()
    data = request.get_json(silent=True) or {}

    destination = str(data.get("destination") or "").strip()
    start_location = str(data.get("start_location") or "Origin").strip()
    title = str(data.get("title") or f"Trip to {destination}").strip()[:180]
    start_date = str(data.get("start_date") or "").strip()
    end_date = str(data.get("end_date") or "").strip()
    days = _parse_int(data.get("days"), 1)
    travelers = _parse_int(data.get("travelers"), 1)
    total_budget = _parse_int(data.get("total_budget"), 0)
    travel_style = str(data.get("travel_style") or "Balanced").strip().title()
    status = str(data.get("status") or "Planned").strip().title()
    notes = str(data.get("notes") or "").strip()[:2000]

    raw_interests = data.get("interests", [])
    interests_str = ", ".join(str(x).strip() for x in raw_interests if str(x).strip()) if isinstance(raw_interests, list) else str(raw_interests).strip()

    if not destination:
        return jsonify({"error": "Destination is required."}), 400
    if days is None or days < 1 or days > 30:
        return jsonify({"error": "Days must be between 1 and 30."}), 400
    if travelers is None or travelers < 1 or travelers > 30:
        return jsonify({"error": "Travelers must be between 1 and 30."}), 400
    if total_budget is None or total_budget < 0:
        return jsonify({"error": "Budget must be non-negative."}), 400
    if travel_style not in VALID_STYLES:
        travel_style = "Balanced"
    if status not in VALID_TRIP_STATUSES:
        status = "Planned"

    itinerary_obj = data.get("itinerary") if isinstance(data.get("itinerary"), dict) else {}
    breakdown_obj = data.get("budget_breakdown") if isinstance(data.get("budget_breakdown"), dict) else itinerary_obj.get("budget_breakdown", {})

    db = get_db()
    try:
        # Avoid accidental duplicate save of exact same trip for this user
        dup = db.fetchone(
            """
            SELECT id FROM trips
            WHERE user_id = ? AND LOWER(destination) = LOWER(?) AND start_date = ? AND end_date = ? AND total_budget = ?
            """,
            (uid, destination, start_date, end_date, total_budget),
        )
        if dup:
            existing = db.fetchone("SELECT * FROM trips WHERE id = ?", (dup["id"],))
            return jsonify({
                **_serialize_trip(existing),
                "duplicate": True,
                "message": "This trip is already saved in your dashboard.",
            }), 200

        trip_id = db.execute(
            """
            INSERT INTO trips (
                user_id, title, start_location, destination, start_date, end_date,
                days, travelers, total_budget, travel_style, interests, status,
                itinerary_json, budget_breakdown_json, weather_json, route_info_json, notes
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                uid,
                title,
                start_location,
                destination,
                start_date,
                end_date,
                days,
                travelers,
                total_budget,
                travel_style,
                interests_str[:255],
                status,
                json.dumps(itinerary_obj),
                json.dumps(breakdown_obj),
                json.dumps(data.get("weather")) if data.get("weather") else None,
                json.dumps(data.get("route_info")) if data.get("route_info") else None,
                notes,
            ),
        )
        db.commit()
        row = db.fetchone("SELECT * FROM trips WHERE id = ?", (trip_id,))
    finally:
        db.close()

    return jsonify(_serialize_trip(row)), 201


@app.route("/api/trips/<int:trip_id>", methods=["GET"])
@login_required_api
def api_trips_get(trip_id: int):
    uid = _current_user_id()
    db = get_db()
    try:
        row = db.fetchone("SELECT * FROM trips WHERE id = ? AND user_id = ?", (trip_id, uid))
    finally:
        db.close()
    if not row:
        return jsonify({"error": "Trip not found."}), 404
    return jsonify(_serialize_trip(row))


@app.route("/api/trips/<int:trip_id>", methods=["PUT"])
@login_required_api
def api_trips_update(trip_id: int):
    uid = _current_user_id()
    data = request.get_json(silent=True) or {}

    db = get_db()
    try:
        existing = db.fetchone("SELECT * FROM trips WHERE id = ? AND user_id = ?", (trip_id, uid))
        if not existing:
            return jsonify({"error": "Trip not found."}), 404

        title = str(data.get("title", existing["title"])).strip()[:180]
        if not title:
            return jsonify({"error": "Trip title cannot be empty."}), 400

        total_budget = _parse_int(data.get("total_budget", existing["total_budget"]), existing["total_budget"])
        if total_budget is None or total_budget < 0:
            return jsonify({"error": "Total budget must be a non-negative number."}), 400

        status = str(data.get("status", existing.get("status") or "Planned")).strip().title()
        if status not in VALID_TRIP_STATUSES:
            return jsonify({"error": "Status must be Planned, Ongoing, or Completed."}), 400

        notes = str(data.get("notes", existing.get("notes") or "")).strip()[:2000]
        start_date = str(data.get("start_date", existing["start_date"])).strip()
        end_date = str(data.get("end_date", existing["end_date"])).strip()

        db.execute(
            """
            UPDATE trips
            SET title = ?, total_budget = ?, status = ?, notes = ?, start_date = ?, end_date = ?, updated_at = CURRENT_TIMESTAMP
            WHERE id = ? AND user_id = ?
            """,
            (title, total_budget, status, notes, start_date, end_date, trip_id, uid),
        )
        db.commit()
        updated = db.fetchone("SELECT * FROM trips WHERE id = ? AND user_id = ?", (trip_id, uid))
    finally:
        db.close()

    return jsonify(_serialize_trip(updated))


@app.route("/api/trips/<int:trip_id>", methods=["DELETE"])
@login_required_api
def api_trips_delete(trip_id: int):
    uid = _current_user_id()
    db = get_db()
    try:
        rc = db.execute_rowcount("DELETE FROM trips WHERE id = ? AND user_id = ?", (trip_id, uid))
        db.commit()
    finally:
        db.close()
    if rc == 0:
        return jsonify({"error": "Trip not found."}), 404
    return jsonify({"success": True, "message": "Trip deleted."})


# ---------------------------------------------------------------------------
# 9. Saved Budget Estimates CRUD
# ---------------------------------------------------------------------------
@app.route("/api/budgets", methods=["GET"])
def api_budgets_list():
    uid = _current_user_id()
    db = get_db()
    try:
        if uid:
            rows = db.fetchall(
                "SELECT * FROM saved_trips WHERE user_id = ? OR user_id IS NULL ORDER BY id DESC",
                (uid,),
            )
        else:
            rows = db.fetchall("SELECT * FROM saved_trips WHERE user_id IS NULL ORDER BY id DESC")
    finally:
        db.close()
    return jsonify(rows)


@app.route("/api/budgets", methods=["POST"])
def api_budgets_create():
    uid = _current_user_id()
    data = request.get_json(silent=True) or {}

    destination = str(data.get("destination") or "").strip()[:150]
    days = _parse_int(data.get("days"), 0)
    travelers = _parse_int(data.get("travelers"), 0)
    estimated_budget = _parse_int(data.get("estimated_budget"), 0)
    travel_style = str(data.get("travel_style") or "Balanced").strip().title()

    if not destination:
        return jsonify({"error": "Destination is required."}), 400
    if days is None or days < 1 or days > 30:
        return jsonify({"error": "Days must be between 1 and 30."}), 400
    if travelers is None or travelers < 1 or travelers > 30:
        return jsonify({"error": "Travelers must be between 1 and 30."}), 400
    if estimated_budget is None or estimated_budget < 500:
        return jsonify({"error": "Estimated budget must be at least ₹500."}), 400
    if travel_style not in VALID_STYLES:
        travel_style = "Balanced"

    db = get_db()
    try:
        if uid:
            dup = db.fetchone(
                """
                SELECT * FROM saved_trips
                WHERE user_id = ? AND LOWER(destination) = LOWER(?) AND days = ? AND travelers = ? AND travel_style = ?
                """,
                (uid, destination, days, travelers, travel_style),
            )
        else:
            dup = db.fetchone(
                """
                SELECT * FROM saved_trips
                WHERE user_id IS NULL AND LOWER(destination) = LOWER(?) AND days = ? AND travelers = ? AND travel_style = ?
                """,
                (destination, days, travelers, travel_style),
            )
        if dup:
            return jsonify({**dup, "duplicate": True, "message": "This budget estimate is already saved."}), 200

        bid = db.execute(
            """
            INSERT INTO saved_trips (user_id, destination, days, travelers, estimated_budget, travel_style)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (uid, destination, days, travelers, estimated_budget, travel_style),
        )
        db.commit()
        row = db.fetchone("SELECT * FROM saved_trips WHERE id = ?", (bid,))
    finally:
        db.close()

    return jsonify(row), 201


@app.route("/api/budgets/<int:budget_id>", methods=["DELETE"])
def api_budgets_delete(budget_id: int):
    uid = _current_user_id()
    db = get_db()
    try:
        if uid:
            rc = db.execute_rowcount(
                "DELETE FROM saved_trips WHERE id = ? AND (user_id = ? OR user_id IS NULL)",
                (budget_id, uid),
            )
        else:
            rc = db.execute_rowcount(
                "DELETE FROM saved_trips WHERE id = ? AND user_id IS NULL",
                (budget_id,),
            )
        db.commit()
    finally:
        db.close()

    if rc == 0:
        return jsonify({"error": "Budget estimate not found."}), 404
    return jsonify({"success": True})


# ---------------------------------------------------------------------------
# 10. Smart Trip Tasks & Checklists CRUD (priorities, deadlines, auto-category)
# ---------------------------------------------------------------------------
@app.route("/api/tasks", methods=["GET"])
@login_required_api
def api_tasks_list():
    uid = _current_user_id()
    q = (request.args.get("q") or "").strip().lower()
    status_filter = (request.args.get("status") or "").strip().title()
    priority_filter = (request.args.get("priority") or "").strip().title()
    category_filter = (request.args.get("category") or "").strip()
    trip_id = _parse_int(request.args.get("trip_id"), None)
    sort_by = (request.args.get("sort") or "due_asc").strip().lower()

    clauses = ["tk.user_id = ?"]
    params = [uid]
    if q:
        like_q = f"%{q}%"
        clauses.append("(LOWER(tk.title) LIKE ? OR LOWER(COALESCE(tk.description, '')) LIKE ? OR LOWER(tk.category) LIKE ?)")
        params.extend([like_q, like_q, like_q])
    if status_filter in VALID_TASK_STATUSES:
        clauses.append("tk.status = ?")
        params.append(status_filter)
    if priority_filter in VALID_TASK_PRIORITIES:
        clauses.append("tk.priority = ?")
        params.append(priority_filter)
    if category_filter and category_filter.lower() != "all":
        clauses.append("LOWER(tk.category) = LOWER(?)")
        params.append(category_filter)
    if trip_id:
        clauses.append("tk.trip_id = ?")
        params.append(trip_id)

    order_map = {
        "due_asc": "CASE WHEN tk.due_date IS NULL OR tk.due_date = '' THEN 1 ELSE 0 END, tk.due_date ASC, tk.id DESC",
        "due_desc": "tk.due_date DESC, tk.id DESC",
        "priority": "CASE tk.priority WHEN 'High' THEN 1 WHEN 'Medium' THEN 2 ELSE 3 END, tk.due_date ASC, tk.id DESC",
        "newest": "tk.id DESC",
        "title": "LOWER(tk.title) ASC",
    }
    order_sql = order_map.get(sort_by, order_map["due_asc"])

    db = get_db()
    try:
        rows = db.fetchall(
            f"""
            SELECT tk.*, COALESCE(tr.destination, '') AS trip_destination
            FROM trip_tasks tk
            LEFT JOIN trips tr ON tk.trip_id = tr.id
            WHERE {' AND '.join(clauses)}
            ORDER BY {order_sql}
            """,
            tuple(params),
        )
    finally:
        db.close()

    return jsonify([_serialize_task(r) for r in rows])


@app.route("/api/tasks", methods=["POST"])
@login_required_api
def api_tasks_create():
    uid = _current_user_id()
    data = request.get_json(silent=True) or {}

    title = str(data.get("title") or "").strip()[:200]
    description = str(data.get("description") or "").strip()[:1000]
    priority = str(data.get("priority") or "Medium").strip().title()
    status = str(data.get("status") or "Pending").strip().title()
    due_date = str(data.get("due_date") or "").strip()
    reminder_time = str(data.get("reminder_time") or "").strip()[:16]
    raw_category = str(data.get("category") or "").strip()
    trip_id = _parse_int(data.get("trip_id"), None)

    if len(title) < 2:
        return jsonify({"error": "Task title must be at least 2 characters."}), 400
    if priority not in VALID_TASK_PRIORITIES:
        return jsonify({"error": "Priority must be High, Medium, or Low."}), 400
    if status not in VALID_TASK_STATUSES:
        status = "Pending"
    if due_date and not _parse_date(due_date):
        return jsonify({"error": "Due date must be in YYYY-MM-DD format."}), 400

    # Auto-categorize if omitted or set to 'Auto'
    category = (
        auto_categorize_task(title, description)
        if not raw_category or raw_category.lower() == "auto"
        else raw_category
    )
    if category not in VALID_CATEGORIES:
        category = auto_categorize_task(title, description)

    db = get_db()
    try:
        if trip_id is not None:
            owned_trip = db.fetchone("SELECT id FROM trips WHERE id = ? AND user_id = ?", (trip_id, uid))
            if not owned_trip:
                return jsonify({"error": "Referenced trip was not found."}), 404

        dup = db.fetchone(
            """
            SELECT id FROM trip_tasks
            WHERE user_id = ? AND LOWER(title) = LOWER(?) AND COALESCE(due_date, '') = ? AND COALESCE(trip_id, 0) = ?
            """,
            (uid, title, due_date, trip_id or 0),
        )
        if dup:
            return jsonify({"error": "A matching task already exists."}), 409

        tid = db.execute(
            """
            INSERT INTO trip_tasks (user_id, trip_id, title, description, category, priority, status, due_date, reminder_time)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (uid, trip_id, title, description, category, priority, status, due_date or None, reminder_time or None),
        )
        db.commit()
        row = db.fetchone(
            """
            SELECT tk.*, COALESCE(tr.destination, '') AS trip_destination
            FROM trip_tasks tk
            LEFT JOIN trips tr ON tk.trip_id = tr.id
            WHERE tk.id = ?
            """,
            (tid,),
        )
    finally:
        db.close()

    return jsonify(_serialize_task(row)), 201


@app.route("/api/tasks/<int:task_id>", methods=["PUT"])
@login_required_api
def api_tasks_update(task_id: int):
    uid = _current_user_id()
    data = request.get_json(silent=True) or {}

    db = get_db()
    try:
        existing = db.fetchone("SELECT * FROM trip_tasks WHERE id = ? AND user_id = ?", (task_id, uid))
        if not existing:
            return jsonify({"error": "Task not found."}), 404

        title = str(data.get("title", existing["title"])).strip()[:200]
        if len(title) < 2:
            return jsonify({"error": "Task title must be at least 2 characters."}), 400

        description = str(data.get("description", existing.get("description") or "")).strip()[:1000]
        priority = str(data.get("priority", existing["priority"])).strip().title()
        if priority not in VALID_TASK_PRIORITIES:
            return jsonify({"error": "Priority must be High, Medium, or Low."}), 400

        status = str(data.get("status", existing["status"])).strip().title()
        if status not in VALID_TASK_STATUSES:
            return jsonify({"error": "Status must be Pending or Completed."}), 400

        due_date = str(data.get("due_date", existing.get("due_date") or "")).strip()
        if due_date and not _parse_date(due_date):
            return jsonify({"error": "Due date must be in YYYY-MM-DD format."}), 400

        reminder_time = str(data.get("reminder_time", existing.get("reminder_time") or "")).strip()[:16]
        raw_cat = data.get("category", existing.get("category") or "General")
        category = (
            auto_categorize_task(title, description)
            if not raw_cat or str(raw_cat).lower() == "auto"
            else str(raw_cat).strip()
        )
        if category not in VALID_CATEGORIES:
            category = auto_categorize_task(title, description)

        trip_id = existing.get("trip_id")
        if "trip_id" in data:
            trip_id = _parse_int(data.get("trip_id"), None)
            if trip_id is not None:
                owned_trip = db.fetchone("SELECT id FROM trips WHERE id = ? AND user_id = ?", (trip_id, uid))
                if not owned_trip:
                    return jsonify({"error": "Referenced trip was not found."}), 404

        db.execute(
            """
            UPDATE trip_tasks
            SET trip_id = ?, title = ?, description = ?, category = ?, priority = ?,
                status = ?, due_date = ?, reminder_time = ?, updated_at = CURRENT_TIMESTAMP
            WHERE id = ? AND user_id = ?
            """,
            (trip_id, title, description, category, priority, status, due_date or None, reminder_time or None, task_id, uid),
        )
        db.commit()
        row = db.fetchone(
            """
            SELECT tk.*, COALESCE(tr.destination, '') AS trip_destination
            FROM trip_tasks tk
            LEFT JOIN trips tr ON tk.trip_id = tr.id
            WHERE tk.id = ?
            """,
            (task_id,),
        )
    finally:
        db.close()

    return jsonify(_serialize_task(row))


@app.route("/api/tasks/<int:task_id>", methods=["DELETE"])
@login_required_api
def api_tasks_delete(task_id: int):
    uid = _current_user_id()
    db = get_db()
    try:
        rc = db.execute_rowcount("DELETE FROM trip_tasks WHERE id = ? AND user_id = ?", (task_id, uid))
        db.commit()
    finally:
        db.close()
    if rc == 0:
        return jsonify({"error": "Task not found."}), 404
    return jsonify({"success": True})


@app.route("/api/tasks/generate-checklist", methods=["POST"])
@login_required_api
def api_tasks_generate_checklist():
    uid = _current_user_id()
    data = request.get_json(silent=True) or {}
    trip_id = _parse_int(data.get("trip_id"), None)
    destination = str(data.get("destination") or "").strip()
    days = _parse_int(data.get("days"), 3)
    start_date = str(data.get("start_date") or "").strip()
    travel_style = str(data.get("travel_style") or "Balanced").strip()
    interests = str(data.get("interests") or "").strip()

    db = get_db()
    try:
        if trip_id is not None:
            trip = db.fetchone("SELECT * FROM trips WHERE id = ? AND user_id = ?", (trip_id, uid))
            if not trip:
                return jsonify({"error": "Trip not found."}), 404
            destination = trip["destination"]
            days = trip["days"]
            start_date = trip["start_date"]
            travel_style = trip["travel_style"]
            interests = trip.get("interests") or ""

        if not destination:
            return jsonify({"error": "Select a saved trip or provide a destination."}), 400

        generated = generate_checklist_for_trip(
            destination=destination,
            days=days,
            start_date=start_date,
            travel_style=travel_style,
            interests=interests,
        )

        created = []
        for item in generated:
            dup = db.fetchone(
                """
                SELECT id FROM trip_tasks
                WHERE user_id = ? AND LOWER(title) = LOWER(?) AND COALESCE(trip_id, 0) = ?
                """,
                (uid, item["title"], trip_id or 0),
            )
            if dup:
                continue
            tid = db.execute(
                """
                INSERT INTO trip_tasks (user_id, trip_id, title, description, category, priority, status, due_date)
                VALUES (?, ?, ?, ?, ?, ?, 'Pending', ?)
                """,
                (uid, trip_id, item["title"], item["description"], item["category"], item["priority"], item["due_date"]),
            )
            row = db.fetchone(
                """
                SELECT tk.*, COALESCE(tr.destination, '') AS trip_destination
                FROM trip_tasks tk
                LEFT JOIN trips tr ON tk.trip_id = tr.id
                WHERE tk.id = ?
                """,
                (tid,),
            )
            created.append(_serialize_task(row))

        db.commit()
    finally:
        db.close()

    return jsonify({
        "created_count": len(created),
        "tasks": created,
        "message": f"Added {len(created)} smart checklist task(s) for {destination}." if created else "Checklist tasks for this trip are already added.",
    }), 201


# ---------------------------------------------------------------------------
# 11. Analytics & Calendar endpoints
# ---------------------------------------------------------------------------
@app.route("/api/analytics", methods=["GET"])
@login_required_api
def api_analytics():
    uid = _current_user_id()
    db = get_db()
    try:
        trips = db.fetchall("SELECT * FROM trips WHERE user_id = ? ORDER BY start_date ASC, id DESC", (uid,))
        tasks = db.fetchall("SELECT * FROM trip_tasks WHERE user_id = ? ORDER BY due_date ASC, id DESC", (uid,))
        budgets = db.fetchall(
            "SELECT * FROM saved_trips WHERE user_id = ? OR user_id IS NULL ORDER BY id DESC",
            (uid,),
        )
    finally:
        db.close()

    today = datetime.now().date().isoformat()
    completed_tasks = sum(1 for t in tasks if t.get("status") == "Completed")
    pending_tasks = len(tasks) - completed_tasks
    overdue_tasks = sum(1 for t in tasks if t.get("status") != "Completed" and t.get("due_date") and t["due_date"] < today)
    completion_rate = round((completed_tasks / len(tasks)) * 100) if tasks else 0

    priority_counts = {"High": 0, "Medium": 0, "Low": 0}
    category_counts = {}
    for t in tasks:
        pr = t.get("priority") or "Medium"
        priority_counts[pr] = priority_counts.get(pr, 0) + 1
        cat = t.get("category") or "General"
        category_counts[cat] = category_counts.get(cat, 0) + 1

    trip_status_counts = {"Planned": 0, "Ongoing": 0, "Completed": 0}
    total_budget = 0
    total_days = 0
    budget_by_dest = {}
    for tr in trips:
        st = tr.get("status") or "Planned"
        trip_status_counts[st] = trip_status_counts.get(st, 0) + 1
        b_amt = int(tr.get("total_budget") or 0)
        total_budget += b_amt
        total_days += int(tr.get("days") or 0)
        dest = tr.get("destination") or "Other"
        budget_by_dest[dest] = budget_by_dest.get(dest, 0) + b_amt

    recommendations = generate_smart_recommendations(trips, tasks, budgets)

    return jsonify({
        "summary": {
            "total_trips": len(trips),
            "total_days": total_days,
            "total_budget": total_budget,
            "saved_estimates": len(budgets),
            "total_tasks": len(tasks),
            "completed_tasks": completed_tasks,
            "pending_tasks": pending_tasks,
            "overdue_tasks": overdue_tasks,
            "completion_rate": completion_rate,
        },
        "priority_breakdown": [{"label": k, "value": v} for k, v in priority_counts.items()],
        "category_breakdown": [
            {"label": k, "value": v}
            for k, v in sorted(category_counts.items(), key=lambda kv: -kv[1])
        ],
        "trip_status_breakdown": [{"label": k, "value": v} for k, v in trip_status_counts.items()],
        "budget_by_destination": [
            {"label": k, "value": v}
            for k, v in sorted(budget_by_dest.items(), key=lambda kv: -kv[1])[:6]
        ],
        "recommendations": recommendations,
    })


@app.route("/api/calendar", methods=["GET"])
@login_required_api
def api_calendar():
    uid = _current_user_id()
    db = get_db()
    try:
        trips = db.fetchall(
            "SELECT id, title, destination, start_date, end_date, days, total_budget, status FROM trips WHERE user_id = ? ORDER BY start_date ASC",
            (uid,),
        )
        tasks = db.fetchall(
            """
            SELECT tk.id, tk.title, tk.category, tk.priority, tk.status, tk.due_date, tk.reminder_time, tk.trip_id,
                   COALESCE(tr.destination, '') AS trip_destination
            FROM trip_tasks tk
            LEFT JOIN trips tr ON tk.trip_id = tr.id
            WHERE tk.user_id = ? AND tk.due_date IS NOT NULL AND tk.due_date != ''
            ORDER BY tk.due_date ASC
            """,
            (uid,),
        )
    finally:
        db.close()

    return jsonify({"trips": trips, "tasks": tasks})


# ---------------------------------------------------------------------------
# 12. Bilingual Voice Assistant (Telugu & English)
# ---------------------------------------------------------------------------
@app.route("/api/voice-assistant", methods=["POST"])
@app.route("/api/chat", methods=["POST"])
def api_voice_assistant():
    data = request.get_json(silent=True) or {}
    query = str(data.get("query") or data.get("message") or "").strip()
    raw_lang = str(data.get("language") or "te-IN").strip()
    if raw_lang.lower() == "english":
        language = "en-IN"
    elif raw_lang.lower() == "telugu":
        language = "te-IN"
    else:
        language = raw_lang if raw_lang in VALID_LANGUAGES else "en-IN"

    destination_context = str(data.get("destination_context") or "").strip()
    if not query:
        return jsonify({"error": "Please speak or type a travel question."}), 400
    if len(query) > 600:
        return jsonify({"error": "Question is too long (max 600 characters)."}), 400

    db = get_db()
    try:
        catalog = db.fetchall("SELECT name, state_or_country, best_season, avg_daily_budget FROM destinations")
    finally:
        db.close()

    reply = answer_voice_query(
        query=query,
        language=language,
        destination_context=destination_context,
        destination_catalog=catalog,
    )
    # Include alias "reply" for legacy callers
    reply.setdefault("reply", reply.get("reply_text", ""))
    return jsonify({"success": True, **reply})


# ---------------------------------------------------------------------------
# 13. Preserved Legacy Jinja2 Routes (under /legacy)
# ---------------------------------------------------------------------------
@app.route("/legacy", methods=["GET"])
def index():
    db = get_db()
    try:
        destinations = db.fetchall("SELECT * FROM destinations ORDER BY id ASC")
        hidden_gems = db.fetchall("SELECT * FROM hidden_gems ORDER BY id ASC")
    finally:
        db.close()
    return render_template(
        "index.html",
        active_page="home",
        destinations=destinations,
        hidden_gems=hidden_gems,
    )


@app.route("/legacy/budget", methods=["GET", "POST"])
def budget():
    db = get_db()
    try:
        destinations = db.fetchall("SELECT * FROM destinations ORDER BY id ASC")
        if request.method == "POST":
            dest = (request.form.get("destination") or "").strip()
            days = max(1, _parse_int(request.form.get("days"), 1))
            travelers = max(1, _parse_int(request.form.get("travelers"), 1))
            est = max(500, _parse_int(request.form.get("estimated_budget"), 2500))
            style = (request.form.get("travel_style") or "Balanced").strip()
            db.execute(
                "INSERT INTO saved_trips (user_id, destination, days, travelers, estimated_budget, travel_style) VALUES (?, ?, ?, ?, ?, ?)",
                (_current_user_id(), dest, days, travelers, est, style),
            )
            db.commit()
            flash("Budget plan saved.", "success")
            return redirect(url_for("budget"))
        saved_trips = db.fetchall("SELECT * FROM saved_trips ORDER BY id DESC LIMIT 10")
    finally:
        db.close()
    return render_template(
        "budget.html",
        active_page="budget",
        destinations=destinations,
        saved_trips=saved_trips,
    )


@app.route("/legacy/hidden-gems", methods=["GET"])
def hidden_gems():
    selected = (request.args.get("category") or "All").strip()
    db = get_db()
    try:
        all_gems = db.fetchall("SELECT * FROM hidden_gems ORDER BY id ASC")
        categories = sorted({g["category"] for g in all_gems})
        gems = all_gems if selected == "All" else [g for g in all_gems if g["category"] == selected]
    finally:
        db.close()
    return render_template(
        "hidden_gems.html",
        active_page="hidden_gems",
        gems=gems,
        categories=categories,
        selected_category=selected,
    )


@app.route("/legacy/itinerary", methods=["GET"])
def itinerary():
    destination = (request.args.get("destination") or "Araku Valley").strip()
    return render_template("itinerary.html", active_page="itinerary", destination=destination)


@app.route("/legacy/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        email = (request.form.get("email") or "").strip().lower()
        password = request.form.get("password") or ""
        db = get_db()
        try:
            row = db.fetchone("SELECT * FROM users WHERE email = ?", (email,))
        finally:
            db.close()
        if row and check_password_hash(row["password_hash"], password):
            session["user_id"] = row["id"]
            session["user_name"] = row["full_name"]
            return redirect(url_for("index"))
        flash("Invalid email or password.", "error")
    return render_template("login.html", active_page="login")


@app.route("/legacy/register", methods=["POST"])
def register():
    full_name = (request.form.get("full_name") or "").strip()
    email = (request.form.get("email") or "").strip().lower()
    password = request.form.get("password") or ""
    if not full_name or not EMAIL_RE.match(email) or len(password) < 6:
        flash("Please provide valid registration details.", "error")
        return redirect(url_for("login"))
    db = get_db()
    try:
        if db.fetchone("SELECT id FROM users WHERE email = ?", (email,)):
            flash("Account already exists.", "error")
            return redirect(url_for("login"))
        uid = db.execute(
            "INSERT INTO users (full_name, email, password_hash) VALUES (?, ?, ?)",
            (full_name, email, generate_password_hash(password)),
        )
        db.commit()
    finally:
        db.close()
    session["user_id"] = uid
    session["user_name"] = full_name
    return redirect(url_for("index"))


@app.route("/legacy/logout", methods=["GET"])
def logout():
    session.clear()
    return redirect(url_for("index"))


# ---------------------------------------------------------------------------
# 14. React SPA Static Serving
# ---------------------------------------------------------------------------
@app.route("/", defaults={"path": ""})
@app.route("/<path:path>")
def serve_spa(path: str):
    if path.startswith("api/"):
        return jsonify({"error": "API endpoint not found."}), 404
    dist_index = FRONTEND_DIST / "index.html"
    if dist_index.exists():
        candidate = (FRONTEND_DIST / path).resolve()
        if path and str(candidate).startswith(str(FRONTEND_DIST.resolve())) and candidate.is_file():
            return send_from_directory(FRONTEND_DIST, path)
        return send_from_directory(FRONTEND_DIST, "index.html")
    # If frontend isn't built yet, fall back cleanly to legacy index or API JSON
    if request.accept_mimetypes.accept_html:
        return redirect(url_for("index"))
    return jsonify({"message": "YatraAI API is running. Build frontend/dist to serve the React SPA.", "status": "ok"})


if __name__ == "__main__":
    status = get_db_status()
    print("\n============================================")
    print("  YatraAI — AI Smart Travel Planner Server")
    print("============================================")
    print("Environment file   :", ENV_FILE)
    print("Database engine    :", status["engine"].upper(), f"({status['reason']})")
    print("Gemini configured  :", bool(os.environ.get("GEMINI_API_KEY", "").strip()))
    print("Gemini model       :", os.environ.get("GEMINI_MODEL", "gemini-2.5-flash"))
    print("Google Maps key    :", bool(os.environ.get("GOOGLE_MAPS_API_KEY", "").strip()))
    print("OpenWeather key    :", bool(os.environ.get("OPENWEATHER_API_KEY", "").strip()))
    print("Frontend dist built:", (FRONTEND_DIST / "index.html").exists())
    print("============================================\n")

    app.run(
        host="127.0.0.1",
        port=int(os.environ.get("PORT", "5000")),
        debug=os.environ.get("FLASK_DEBUG", "false").lower() == "true",
    )
