# YatraAI — AI Smart Travel Planner

A full-stack AI-powered travel planning platform built with **React 18 (Vite)**, **Python Flask**, **MySQL 8.0** (with automatic cached SQLite fallback), **Google Gemini AI** (with structured offline fallback), **Google Maps Platform / Open-Meteo Geocoding**, **Live Weather**, **Bilingual Telugu & English Voice Assistant**, **Smart Task Checklists**, **Monthly Calendar**, **Analytics Dashboard**, **Light & Dark Themes**, and **PDF Itinerary Export**.

---

## Features

1. **Smart AI Trip Planner (`/planner`)**
   - Input origin, destination, travel dates, travelers, budget, travel style (`Budget`, `Balanced`, `Luxury`), and interests.
   - Live day-count calculation, client + server validation (1–30 days, budget ≥ ₹500).
   - Generates personalized day-wise schedules (`morning`, `afternoon`, `evening`, estimated daily cost), 4-way visual budget split (`DonutChart`), affordable hotels, local restaurants, hidden gems, and money-saving alternatives.
   - Uses **Google Gemini API** when configured, with a reliable budget-aware **offline smart fallback** when the AI service is unreachable or unconfigured.
2. **Smart Trip Tasks & Checklists (`/tasks`)**
   - Create, edit, delete, and toggle tasks (`Pending` / `Completed`) linked to trips or standalone.
   - Priorities (`High`, `Medium`, `Low`), due dates, reminder times, overdue indicators, and **automatic category classification** (`Booking`, `Transport`, `Packing`, `Documents`, `Budget`, `Food`, `Sightseeing`, `General`).
   - One-click **Generate AI Checklist** for any saved trip or custom destination.
   - Full search, status/priority/category filtering, sorting, progress ring, and KPI cards.
3. **Travel & Task Calendar (`/calendar`)**
   - Interactive monthly calendar plotting saved trips across their travel dates and task deadlines by due date.
   - Click any day to inspect scheduled trips, toggle task completion inline, or add a task for that date.
4. **Budget-Based Travel Planning (`/budget`)**
   - Visual donut chart breaking budgets down into Accommodation (45%), Food (25%), Transport (20%), and Activities (10%).
   - Per-person cost estimate, duplicate prevention, confirmation modal for deletion, and direct handoff to AI Trip Planner.
5. **Hidden Gems Discovery (`/hidden-gems`)**
   - Search and filter lesser-known attractions by interest (`Nature`, `Adventure`, `Heritage`, `Waterfalls`, `Photography`, `Geology`), complete with nearby attractions, entry fees, and Google Maps links.
6. **Bilingual Telugu & English Voice Assistant (`/voice`)**
   - Speech-to-Text (`SpeechRecognition`) and Text-to-Speech (`SpeechSynthesis`) in **Telugu (`te-IN`)** and **English (`en-IN`)**, with stop/replay controls, session history, and offline bilingual guide fallback.
7. **Traveler Analytics & Dashboard (`/dashboard`)**
   - Real DB-driven KPIs, task priority donut chart, budget-by-destination bar chart, and personalized smart recommendations.
   - Search, status filter (`Planned`, `Ongoing`, `Completed`), sort, inline edit, expandable schedules, AI checklist shortcut, and formatted multi-day **PDF export** (`jspdf`) with page footers.
   - Live system status badges showing database engine and API integration state.
8. **Modern SaaS UI/UX**
   - Persistent **Dark Mode & Light Mode** toggle (with zero-flash boot script).
   - Toast notification system, shimmer loading skeletons, confirmation modals, empty states, smooth transitions, and responsive desktop/tablet/mobile layouts.

---

## Project Structure

```text
AI-Smart-Travel-Planner/
├── app.py                        # Flask REST API, auth, security headers, legacy routes & SPA server
├── requirements.txt              # Python dependencies
├── .env.example                  # Environment variable template
├── backend/
│   ├── db.py                     # Unified MySQL 8.0 + SQLite layer with non-destructive migrations
│   └── services/
│       ├── ai_service.py         # Gemini AI, smart fallback, auto-categorizer, checklist & recommendations
│       ├── maps_service.py       # Google Maps Distance Matrix, Geocoding, Places & Open-Meteo fallback
│       └── weather_service.py    # OpenWeatherMap / Open-Meteo live weather & packing tips
├── database/
│   ├── schema.sql                # MySQL 8.0 schema (users, destinations, hidden_gems, trips, saved_trips, trip_tasks)
│   └── database.db               # Local SQLite database (auto-initialized)
├── frontend/                     # React.js + Vite SPA
│   ├── index.html                # Theme-aware HTML entry
│   ├── package.json
│   ├── vite.config.js
│   └── src/
│       ├── api.js
│       ├── App.jsx
│       ├── context/              # AuthContext, ThemeContext, ToastContext
│       ├── components/           # Navbar, Footer, Charts, LoadingSkeleton, MapPreview, WeatherWidget
│       ├── pages/                # Home, Planner, Tasks, Calendar, Budget, HiddenGems, Voice, Dashboard, Login
│       ├── styles/app.css        # Complete light/dark design system
│       └── utils/pdfExport.js    # Multi-day PDF generator with page footers
├── static/                       # Destination SVG illustrations & legacy assets
└── templates/                    # Preserved Jinja2 templates (served under /legacy/*)
```

---

## Environment Configuration (`.env`)

Copy `.env.example` to `.env` inside `AI-Smart-Travel-Planner/` and fill in your credentials (**never commit `.env` to Git**):

```env
FLASK_SECRET_KEY=replace-with-a-strong-random-secret-key
FLASK_DEBUG=true
PORT=5000
SESSION_COOKIE_SECURE=false

# Database (auto = MySQL 8.0 when reachable, otherwise cached SQLite fallback)
DB_MODE=auto
MYSQL_HOST=127.0.0.1
MYSQL_PORT=3306
MYSQL_USER=root
MYSQL_PASSWORD=your_mysql_password
MYSQL_DATABASE=ai_smart_travel_planner

# API Keys (stored server-side only; never exposed to frontend)
GEMINI_API_KEY=your_google_gemini_api_key
GEMINI_MODEL=gemini-2.5-flash
GOOGLE_MAPS_API_KEY=your_google_maps_api_key
OPENWEATHER_API_KEY=optional_openweathermap_api_key
```

---

## Installation & Running Locally

### Option A — Single-Server Mode (Recommended)

```powershell
cd AI-Smart-Travel-Planner
..\.venv\Scripts\Activate.ps1
pip install -r requirements.txt

cd frontend
npm install
npm run build
cd ..

python app.py
```

Open `http://127.0.0.1:5000` in your browser.

### Option B — Development Mode (Hot Reload)

Terminal 1 (Flask API):
```powershell
cd AI-Smart-Travel-Planner
..\.venv\Scripts\Activate.ps1
python app.py
```

Terminal 2 (React + Vite):
```powershell
cd AI-Smart-Travel-Planner\frontend
npm run dev
```

Open `http://localhost:5173` (Vite proxies `/api/*` and `/static/*` to Flask on port `5000`).

---

## Key API Endpoints

- `GET /api/health` — Database engine & API integration status
- `POST /api/auth/register`, `POST /api/auth/login`, `POST /api/auth/logout`, `GET /api/auth/me`, `PUT /api/auth/profile`
- `GET /api/destinations?q=&category=`
- `GET /api/hidden-gems?q=&category=&interest=`
- `GET /api/weather?destination=&lat=&lon=`
- `GET /api/maps/route?origin=&destination=`
- `POST /api/trips/generate` (also `/api/generate-trip`, `/api/generate-itinerary`)
- `GET /api/trips?q=&status=&sort=`, `POST /api/trips`, `GET/PUT/DELETE /api/trips/<id>`
- `GET /api/budgets`, `POST /api/budgets`, `DELETE /api/budgets/<id>`
- `GET /api/tasks?q=&status=&priority=&category=&sort=`, `POST /api/tasks`, `PUT/DELETE /api/tasks/<id>`, `POST /api/tasks/generate-checklist`
- `GET /api/analytics` — Aggregated KPIs, chart datasets & personalized recommendations
- `GET /api/calendar` — Trips & task deadlines for calendar view
- `POST /api/voice-assistant` (also `/api/chat`) — Bilingual Telugu & English AI assistant

Legacy Jinja2 pages remain preserved under `/legacy`, `/legacy/budget`, `/legacy/hidden-gems`, `/legacy/itinerary`, and `/legacy/login`.

## Demo Account

- **Email:** `demo@yatraai.com`
- **Password:** `travel123`

## Security Highlights

- Passwords hashed with `werkzeug.security` (never stored or returned in plaintext).
- API keys read strictly server-side from `.env`.
- `HttpOnly` & `SameSite=Lax` session cookies, restricted CORS with credentials, 2 MB payload limit, and security response headers (`X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy`).
- Strict input validation, parameterized SQL queries, MySQL identifier sanitization, duplicate guards, and user-ownership checks on all personal resources.
