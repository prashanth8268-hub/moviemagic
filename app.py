"""
Movie Magic - Smart Movie Ticket Booking System
Single-file Flask Backend with Amazon DynamoDB, Amazon SNS, and Local Demo Mode.

Security:
- Never hardcodes AWS access keys or secret keys.
- Uses Boto3's default credential provider chain (EC2 IAM Instance Profile on AWS).
- Environment variables store only non-secret configuration (region, table names, SNS ARN).
"""

from __future__ import annotations

import copy
import hashlib
import json
import logging
import os
import re
import threading
import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from functools import wraps
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import boto3
from botocore.config import Config as BotoConfig
from botocore.exceptions import BotoCoreError, ClientError, NoCredentialsError
from dotenv import load_dotenv
from flask import (
    Flask,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from werkzeug.security import check_password_hash, generate_password_hash

# ---------------------------------------------------------------------------
# Bootstrap & Configuration
# ---------------------------------------------------------------------------
BASE_DIR = Path(__file__).resolve().parent
INSTANCE_DIR = BASE_DIR / "instance"
INSTANCE_DIR.mkdir(parents=True, exist_ok=True)
DEMO_DATA_FILE = INSTANCE_DIR / "demo_data.json"

load_dotenv(BASE_DIR / ".env")

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("movie_magic")

app = Flask(
    __name__,
    template_folder=str(BASE_DIR / "templates"),
    static_folder=str(BASE_DIR / "static"),
)
app.config["SECRET_KEY"] = os.getenv(
    "FLASK_SECRET_KEY", "movie-magic-local-dev-secret-change-in-production"
)
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["SESSION_COOKIE_SECURE"] = (
    os.getenv("SESSION_COOKIE_SECURE", "false").lower() == "true"
)
app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(hours=12)

AWS_REGION = os.getenv("AWS_REGION", "ap-south-1")
APP_MODE_CONFIG = os.getenv("APP_MODE", "auto").strip().lower()
SNS_TOPIC_ARN = os.getenv("SNS_TOPIC_ARN", "").strip()

TABLE_NAMES = {
    "users": os.getenv("DYNAMODB_USERS_TABLE", "MovieMagic_Users"),
    "movies": os.getenv("DYNAMODB_MOVIES_TABLE", "MovieMagic_Movies"),
    "theatres": os.getenv("DYNAMODB_THEATRES_TABLE", "MovieMagic_Theatres"),
    "shows": os.getenv("DYNAMODB_SHOWS_TABLE", "MovieMagic_Shows"),
    "bookings": os.getenv("DYNAMODB_BOOKINGS_TABLE", "MovieMagic_Bookings"),
    "notifications": os.getenv(
        "DYNAMODB_NOTIFICATIONS_TABLE", "MovieMagic_Notifications"
    ),
}

EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}$")
PHONE_RE = re.compile(r"^[0-9+\-\s()]{7,18}$")

CONVENIENCE_FEE_PER_SEAT = 28
GST_RATE = 0.18
MAX_SEATS_PER_BOOKING = 10

PROMO_CODES: Dict[str, Dict[str, Any]] = {
    "MAGIC50": {
        "type": "flat",
        "value": 50,
        "min_amount": 300,
        "description": "Flat ₹50 off on orders above ₹300",
    },
    "FIRST100": {
        "type": "flat",
        "value": 100,
        "min_amount": 500,
        "description": "Flat ₹100 off on bookings above ₹500",
    },
    "WEEKEND15": {
        "type": "percent",
        "value": 15,
        "max_discount": 200,
        "min_amount": 250,
        "description": "15% off up to ₹200 on weekend shows",
    },
}

DEFAULT_ROWS_CONFIG: List[Dict[str, Any]] = [
    {"row": "A", "tier": "regular", "seats": 10, "aisles_after": [2, 8]},
    {"row": "B", "tier": "regular", "seats": 10, "aisles_after": [2, 8]},
    {"row": "C", "tier": "regular", "seats": 10, "aisles_after": [2, 8]},
    {"row": "D", "tier": "premium", "seats": 12, "aisles_after": [3, 9]},
    {"row": "E", "tier": "premium", "seats": 12, "aisles_after": [3, 9]},
    {"row": "F", "tier": "premium", "seats": 12, "aisles_after": [3, 9]},
    {"row": "G", "tier": "recliner", "seats": 8, "aisles_after": [2, 6]},
    {"row": "H", "tier": "recliner", "seats": 8, "aisles_after": [2, 6]},
]

CITIES_DEFAULT = ["Mumbai", "Bengaluru", "Hyderabad", "Delhi NCR"]

# ---------------------------------------------------------------------------
# Helpers: Serialization, Validation, Seat Layout, QR Pattern
# ---------------------------------------------------------------------------


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def from_decimal(obj: Any) -> Any:
    """Recursively convert DynamoDB Decimal values into int/float."""
    if isinstance(obj, Decimal):
        return int(obj) if obj % 1 == 0 else float(obj)
    if isinstance(obj, dict):
        return {k: from_decimal(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [from_decimal(i) for i in obj]
    return obj


def to_decimal(obj: Any) -> Any:
    """Recursively convert float values into Decimal for DynamoDB storage."""
    if isinstance(obj, float):
        return Decimal(str(round(obj, 2)))
    if isinstance(obj, dict):
        return {k: to_decimal(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [to_decimal(i) for i in obj]
    return obj


def generate_seat_map(show: Dict[str, Any]) -> Dict[str, Any]:
    """Build structured seat layout with pricing, tiers, and live availability."""
    rows_config = show.get("rows_config") or DEFAULT_ROWS_CONFIG
    prices = show.get("prices") or {"regular": 180, "premium": 290, "recliner": 480}
    booked = set(show.get("booked_seats") or [])

    rows_output: List[Dict[str, Any]] = []
    total_seats = 0
    booked_count = 0

    for row_def in rows_config:
        row_label = row_def["row"]
        tier = row_def["tier"]
        seat_total = int(row_def["seats"])
        aisles = set(row_def.get("aisles_after") or [])
        tier_price = int(prices.get(tier, 200))
        seats_list = []
        for num in range(1, seat_total + 1):
            code = f"{row_label}{num}"
            is_booked = code in booked
            total_seats += 1
            if is_booked:
                booked_count += 1
            seats_list.append(
                {
                    "code": code,
                    "number": num,
                    "tier": tier,
                    "price": tier_price,
                    "booked": is_booked,
                    "aisle_after": num in aisles,
                }
            )
        rows_output.append(
            {
                "row": row_label,
                "tier": tier,
                "price": tier_price,
                "seats": seats_list,
            }
        )

    available_seats = max(0, total_seats - booked_count)
    occupancy_pct = round((booked_count / total_seats) * 100, 1) if total_seats else 0.0
    if available_seats == 0:
        availability_label = "Sold Out"
        availability_level = "soldout"
    elif occupancy_pct >= 75:
        availability_label = "Almost Full"
        availability_level = "critical"
    elif occupancy_pct >= 45:
        availability_label = "Filling Fast"
        availability_level = "warning"
    else:
        availability_label = "Available"
        availability_level = "ok"

    return {
        "rows": rows_output,
        "prices": {k: int(v) for k, v in prices.items()},
        "total_seats": total_seats,
        "booked_seats_count": booked_count,
        "available_seats": available_seats,
        "occupancy_pct": occupancy_pct,
        "availability_label": availability_label,
        "availability_level": availability_level,
    }


def compute_show_summary(show: Dict[str, Any]) -> Dict[str, Any]:
    """Attach computed availability & min price without mutating raw record."""
    layout = generate_seat_map(show)
    item = copy.deepcopy(show)
    item["total_seats"] = layout["total_seats"]
    item["booked_seats_count"] = layout["booked_seats_count"]
    item["available_seats"] = layout["available_seats"]
    item["occupancy_pct"] = layout["occupancy_pct"]
    item["availability_label"] = layout["availability_label"]
    item["availability_level"] = layout["availability_level"]
    item["min_price"] = min(layout["prices"].values()) if layout["prices"] else 180
    item["max_price"] = max(layout["prices"].values()) if layout["prices"] else 480
    return item


def calculate_promo_discount(
    code: Optional[str], subtotal: float
) -> Tuple[Optional[str], float, Optional[str]]:
    """Validate promo code and return (normalized_code, discount_amount, message)."""
    if not code:
        return None, 0.0, None
    normalized = code.strip().upper()
    promo = PROMO_CODES.get(normalized)
    if not promo:
        return None, 0.0, f"Promo code '{normalized}' is invalid or expired."
    min_amount = float(promo.get("min_amount", 0))
    if subtotal < min_amount:
        return (
            None,
            0.0,
            f"Code '{normalized}' requires a minimum ticket subtotal of ₹{int(min_amount)}.",
        )
    if promo["type"] == "flat":
        discount = min(float(promo["value"]), subtotal)
    else:
        raw = subtotal * (float(promo["value"]) / 100.0)
        discount = min(raw, float(promo.get("max_discount", raw)), subtotal)
    return normalized, round(discount, 2), f"Applied {normalized}: saved ₹{discount:.2f}!"


def sanitize_user(user: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    if not user:
        return None
    safe = {k: v for k, v in user.items() if k != "password_hash"}
    return safe


def build_qr_matrix(seed_text: str, size: int = 15) -> List[List[int]]:
    """Generate a deterministic finder-patterned verification matrix for digital ticket display."""
    digest = hashlib.sha256(seed_text.encode("utf-8")).digest()
    matrix = [[0] * size for _ in range(size)]

    def draw_finder(r0: int, c0: int) -> None:
        for r in range(5):
            for c in range(5):
                if r in (0, 4) or c in (0, 4) or (r == 2 and c == 2):
                    matrix[r0 + r][c0 + c] = 1

    draw_finder(0, 0)
    draw_finder(0, size - 5)
    draw_finder(size - 5, 0)

    bit_index = 0
    for r in range(size):
        for c in range(size):
            in_tl = r < 6 and c < 6
            in_tr = r < 6 and c >= size - 6
            in_bl = r >= size - 6 and c < 6
            if in_tl or in_tr or in_bl:
                continue
            byte_val = digest[(bit_index // 8) % len(digest)]
            bit = (byte_val >> (bit_index % 8)) & 1
            matrix[r][c] = bit
            bit_index += 1
    return matrix


# ---------------------------------------------------------------------------
# Realistic Seed Data Generator (Movie Magic Domain)
# ---------------------------------------------------------------------------


def build_seed_data() -> Dict[str, Any]:
    """Generate rich, domain-authentic sample data for Local Demo Mode."""
    today = date.today()
    now_iso = utc_now_iso()

    users = [
        {
            "user_id": "USR-ADMIN-01",
            "email": "admin@moviemagic.demo",
            "full_name": "Priya Nair",
            "phone": "+91 98200 11223",
            "preferred_city": "Mumbai",
            "password_hash": generate_password_hash("Admin@123"),
            "role": "admin",
            "sns_subscription_arn": "simulated:admin-subscribed",
            "created_at": now_iso,
        },
        {
            "user_id": "USR-USER-01",
            "email": "aarav@moviemagic.demo",
            "full_name": "Aarav Mehta",
            "phone": "+91 98765 43210",
            "preferred_city": "Bengaluru",
            "password_hash": generate_password_hash("User@123"),
            "role": "user",
            "sns_subscription_arn": "simulated:aarav-subscribed",
            "created_at": now_iso,
        },
    ]

    movies = [
        {
            "movie_id": "MOV-101",
            "title": "Solaris Horizon",
            "tagline": "When the last star dims, one crew ignites the sky.",
            "synopsis": "A deep-space cartographer and a rebellious flight engineer race toward a collapsing golden solar ring to rescue a stranded orbital colony. Engineered from the ground up for towering IMAX screens and seismic spatial audio.",
            "genres": ["Sci-Fi", "Adventure"],
            "language": "English",
            "languages_available": ["English", "Hindi"],
            "formats": ["IMAX 3D", "Dolby Atmos", "2D"],
            "duration_min": 148,
            "certificate": "UA",
            "rating": 4.8,
            "votes": 24890,
            "release_date": (today - timedelta(days=5)).isoformat(),
            "director": "Rohan Kulkarni",
            "cast": ["Dev Sharma", "Elena Vance", "Kabir Rao", "Maya Lin"],
            "poster_url": "/static/images/poster-solaris.svg",
            "accent_color": "#F5B731",
            "status": "now_showing",
            "featured": True,
        },
        {
            "movie_id": "MOV-102",
            "title": "Midnight Raga",
            "tagline": "Two strangers. One monsoon night. A symphony that changed everything.",
            "synopsis": "Beneath the flickering lanterns of old Mumbai, a classically trained violinist and an architect chasing a forgotten melody cross paths over seven unforgettable evenings during the height of the rains.",
            "genres": ["Romance", "Musical", "Drama"],
            "language": "Hindi",
            "languages_available": ["Hindi", "Tamil"],
            "formats": ["Dolby Atmos", "2D"],
            "duration_min": 134,
            "certificate": "U",
            "rating": 4.6,
            "votes": 18420,
            "release_date": (today - timedelta(days=9)).isoformat(),
            "director": "Ananya Iyer",
            "cast": ["Vikramaditya Sen", "Tara Kapoor", "Neeraj Bose"],
            "poster_url": "/static/images/poster-raga.svg",
            "accent_color": "#14B8A6",
            "status": "now_showing",
            "featured": True,
        },
        {
            "movie_id": "MOV-103",
            "title": "Iron Pulse",
            "tagline": "Zero brakes. Zero backup. One hundred minutes to dawn.",
            "synopsis": "When an encrypted transit grid is hijacked across a rain-drenched coastal metropolis, a retired courier pilot takes control of a prototype interceptor bike to outrun an army of mercenaries.",
            "genres": ["Action", "Thriller"],
            "language": "English",
            "languages_available": ["English", "Hindi", "Telugu"],
            "formats": ["4DX", "IMAX 3D", "2D"],
            "duration_min": 129,
            "certificate": "UA",
            "rating": 4.5,
            "votes": 31205,
            "release_date": (today - timedelta(days=2)).isoformat(),
            "director": "Marcus Hale",
            "cast": ["Siddharth Menon", "Claire Cross", "Arjun Verma"],
            "poster_url": "/static/images/poster-iron.svg",
            "accent_color": "#E50914",
            "status": "now_showing",
            "featured": True,
        },
        {
            "movie_id": "MOV-104",
            "title": "The Last Monsoon",
            "tagline": "Every tide washes a secret back to shore.",
            "synopsis": "In a misty harbour town cut off by storms, a sharp-eyed detective investigates the disappearance of a lighthouse keeper and uncovers a thirty-year pact tied to the town's founding families.",
            "genres": ["Mystery", "Crime", "Drama"],
            "language": "Telugu",
            "languages_available": ["Telugu", "Hindi", "Malayalam"],
            "formats": ["2D", "Dolby Atmos"],
            "duration_min": 141,
            "certificate": "UA",
            "rating": 4.7,
            "votes": 15640,
            "release_date": (today - timedelta(days=12)).isoformat(),
            "director": "Karthik Reddy",
            "cast": ["Nikhil Varma", "Shruti Nair", "Prakash Deshmukh"],
            "poster_url": "/static/images/poster-monsoon.svg",
            "accent_color": "#38BDF8",
            "status": "now_showing",
            "featured": False,
        },
        {
            "movie_id": "MOV-105",
            "title": "Cloud Kingdom",
            "tagline": "Adventure begins where the map runs out of sky.",
            "synopsis": "Armed with a pocket compass and a wooden sky-skiff, twelve-year-old Mira sets sail between floating emerald islands to restore the drifting lanterns before the longest winter arrives.",
            "genres": ["Animation", "Family", "Adventure"],
            "language": "English",
            "languages_available": ["English", "Hindi"],
            "formats": ["3D", "2D"],
            "duration_min": 108,
            "certificate": "U",
            "rating": 4.9,
            "votes": 22110,
            "release_date": (today - timedelta(days=6)).isoformat(),
            "director": "Meera Krishnan",
            "cast": ["Riya Sen (Voice)", "Daniel Cho (Voice)", "Kunal Roy (Voice)"],
            "poster_url": "/static/images/poster-cloud.svg",
            "accent_color": "#A78BFA",
            "status": "now_showing",
            "featured": False,
        },
        {
            "movie_id": "MOV-106",
            "title": "Velvet Heist",
            "tagline": "Stealing the emerald was easy. Returning it before curtain call is art.",
            "synopsis": "A charismatic stage magician, a retired safecracker, and an opera impresario team up to liberate a priceless Art Deco diamond during the grand opening gala—if they can stop double-crossing each other.",
            "genres": ["Crime", "Comedy"],
            "language": "English",
            "languages_available": ["English", "Hindi"],
            "formats": ["2D", "Dolby Atmos"],
            "duration_min": 119,
            "certificate": "UA",
            "rating": 4.4,
            "votes": 11890,
            "release_date": (today - timedelta(days=14)).isoformat(),
            "director": "Nadia D'Souza",
            "cast": ["Karan Oberoi", "Sonia Bell", "Rajeev Malhotra"],
            "poster_url": "/static/images/poster-velvet.svg",
            "accent_color": "#FB7185",
            "status": "now_showing",
            "featured": False,
        },
        {
            "movie_id": "MOV-107",
            "title": "Echoes of Amber",
            "tagline": "Some memories stay warm long after the century turns.",
            "synopsis": "Spanning three generations between Jaipur and Vienna, a restoration artist discovers hidden letters woven inside a century-old tapestry that unlock an untold family romance.",
            "genres": ["Drama", "Romance"],
            "language": "Hindi",
            "languages_available": ["Hindi", "English"],
            "formats": ["2D", "Dolby Atmos"],
            "duration_min": 136,
            "certificate": "U",
            "rating": 4.7,
            "votes": 4210,
            "release_date": (today + timedelta(days=12)).isoformat(),
            "director": "Zoya Mirza",
            "cast": ["Ishaan Chatterjee", "Dia Malhotra", "Farhan Ali"],
            "poster_url": "/static/images/poster-amber.svg",
            "accent_color": "#F97316",
            "status": "coming_soon",
            "featured": False,
        },
        {
            "movie_id": "MOV-108",
            "title": "Apex Circuit",
            "tagline": "Three hundred kilometres an hour. Zero room for doubt.",
            "synopsis": "Inside the ruthless world of night-time electric endurance racing, an underdog rookie challenges a five-time champion through torrential mountain circuits for the world title.",
            "genres": ["Action", "Drama"],
            "language": "English",
            "languages_available": ["English", "Hindi", "Tamil"],
            "formats": ["IMAX 3D", "4DX", "Dolby Atmos"],
            "duration_min": 144,
            "certificate": "UA",
            "rating": 4.8,
            "votes": 6890,
            "release_date": (today + timedelta(days=20)).isoformat(),
            "director": "Vikram Bedi",
            "cast": ["Lucas Reid", "Kavya Sundaram", "Omar Sheikh"],
            "poster_url": "/static/images/poster-apex.svg",
            "accent_color": "#22D3EE",
            "status": "coming_soon",
            "featured": False,
        },
    ]

    theatres = [
        {
            "theatre_id": "TH-MUM-01",
            "name": "Movie Magic Luxe IMAX",
            "city": "Mumbai",
            "area": "Lower Parel",
            "address": "High Street Phoenix, Senapati Bapat Marg, Mumbai 400013",
            "screens": ["IMAX Hall 1", "Dolby Audi 2", "Recliner Lounge 3"],
            "amenities": ["IMAX Laser", "Dolby Atmos", "Recliners", "Valet Parking", "Gourmet Café"],
        },
        {
            "theatre_id": "TH-MUM-02",
            "name": "Aurora Premiere Cinemas",
            "city": "Mumbai",
            "area": "Bandra West",
            "address": "Linking Road Plaza, Bandra West, Mumbai 400050",
            "screens": ["Audi 1", "Audi 2", "VIP Deck"],
            "amenities": ["Dolby Atmos", "M-Ticket", "Gourmet Café"],
        },
        {
            "theatre_id": "TH-BLR-01",
            "name": "Movie Magic Stellar Dome",
            "city": "Bengaluru",
            "area": "Indiranagar",
            "address": "100 Feet Road, Indiranagar, Bengaluru 560038",
            "screens": ["IMAX Dome 1", "4DX Arena", "Dolby Audi 3"],
            "amenities": ["IMAX Laser", "4DX Motion", "Recliners", "Food Court"],
        },
        {
            "theatre_id": "TH-BLR-02",
            "name": "Orion Grand Multiplex",
            "city": "Bengaluru",
            "area": "Rajajinagar",
            "address": "Brigade Gateway Campus, Malleshwaram West, Bengaluru 560055",
            "screens": ["Screen 1", "Screen 2", "Luxe 3"],
            "amenities": ["Dolby Atmos", "Recliners", "Valet Parking", "Wheelchair Access"],
        },
        {
            "theatre_id": "TH-HYD-01",
            "name": "CineCrown Jubilee",
            "city": "Hyderabad",
            "area": "Jubilee Hills",
            "address": "Road No. 36, Jubilee Hills, Hyderabad 500033",
            "screens": ["BigPix 1", "Dolby Audi 2", "Gold Lounge"],
            "amenities": ["IMAX Laser", "Dolby Atmos", "Recliners", "Snack Bar"],
        },
        {
            "theatre_id": "TH-DEL-01",
            "name": "Movie Magic Imperial",
            "city": "Delhi NCR",
            "area": "Saket",
            "address": "Select Citywalk Mall, Saket District Centre, New Delhi 110017",
            "screens": ["IMAX Hall 1", "4DX Studio", "Audi 3"],
            "amenities": ["IMAX Laser", "4DX Motion", "Dolby Atmos", "Valet Parking"],
        },
    ]

    # Dynamically schedule showtimes across today .. today+4 so shows are always fresh
    shows: List[Dict[str, Any]] = []
    time_slots = [
        ("10:15", {"regular": 180, "premium": 260, "recliner": 420}),
        ("13:45", {"regular": 210, "premium": 300, "recliner": 480}),
        ("17:30", {"regular": 240, "premium": 340, "recliner": 540}),
        ("20:45", {"regular": 260, "premium": 380, "recliner": 590}),
    ]
    now_showing_ids = [m["movie_id"] for m in movies if m["status"] == "now_showing"]
    movie_map = {m["movie_id"]: m for m in movies}

    sample_seat_pools = [
        ["D5", "D6", "D7", "E5", "E6", "E7", "E8", "F6", "F7", "G3", "G4"],
        ["C4", "C5", "D4", "D5", "D6", "D7", "D8", "E4", "E5", "E6", "E7", "E8", "E9", "F5", "F6", "F7", "G5", "G6", "H3", "H4"],
        ["A3", "A4", "B5", "B6", "D6", "D7", "E6", "E7"],
        ["B4", "B5", "B6", "C3", "C4", "C5", "C6", "D3", "D4", "D5", "D6", "D7", "D8", "D9", "E3", "E4", "E5", "E6", "E7", "E8", "F4", "F5", "F6", "F7", "F8", "G2", "G3", "G4", "G5", "G6", "G7", "H1", "H2", "H5", "H6"],
    ]

    show_counter = 1
    for day_offset in range(5):
        show_dt = (today + timedelta(days=day_offset)).isoformat()
        for t_idx, theatre in enumerate(theatres):
            # Each theatre hosts 3-4 rotating movies per day
            selected_movies = [
                now_showing_ids[(t_idx + day_offset + offset) % len(now_showing_ids)]
                for offset in range(4)
            ]
            for m_idx, movie_id in enumerate(selected_movies):
                movie = movie_map[movie_id]
                # 2 time slots per movie per theatre to keep browsing rich yet uncluttered
                slot_indices = [m_idx % 2, (m_idx % 2) + 2]
                for s_i in slot_indices:
                    show_time, prices = time_slots[s_i]
                    fmt = movie["formats"][(t_idx + s_i) % len(movie["formats"])]
                    if fmt == "IMAX 3D":
                        prices = {k: v + 70 for k, v in prices.items()}
                    elif fmt == "4DX":
                        prices = {k: v + 100 for k, v in prices.items()}
                    screen = theatre["screens"][m_idx % len(theatre["screens"])]
                    pool = sample_seat_pools[(show_counter + day_offset) % len(sample_seat_pools)]
                    show_id = f"SH-{show_counter:04d}"
                    shows.append(
                        {
                            "show_id": show_id,
                            "movie_id": movie_id,
                            "theatre_id": theatre["theatre_id"],
                            "city": theatre["city"],
                            "screen_name": screen,
                            "format": fmt,
                            "language": movie["language"],
                            "show_date": show_dt,
                            "show_time": show_time,
                            "prices": prices,
                            "rows_config": DEFAULT_ROWS_CONFIG,
                            "booked_seats": list(pool),
                            "seat_version": 1,
                            "status": "active",
                        }
                    )
                    show_counter += 1

    # Pick one upcoming Bengaluru show for Aarav's sample booking so My Bookings looks lived-in
    sample_show = next(
        (s for s in shows if s["city"] == "Bengaluru" and s["movie_id"] == "MOV-101"),
        shows[0],
    )
    sample_seats = ["E10", "E11"]
    for sc in sample_seats:
        if sc not in sample_show["booked_seats"]:
            sample_show["booked_seats"].append(sc)
    sample_movie = movie_map[sample_show["movie_id"]]
    sample_theatre = next(t for t in theatres if t["theatre_id"] == sample_show["theatre_id"])
    p_prem = int(sample_show["prices"]["premium"])
    subtotal = p_prem * 2
    conv_fee = CONVENIENCE_FEE_PER_SEAT * 2
    tax = round(conv_fee * GST_RATE, 2)
    total = round(subtotal + conv_fee + tax, 2)

    bookings = [
        {
            "booking_id": "MM-7K4X29",
            "user_email": "aarav@moviemagic.demo",
            "user_name": "Aarav Mehta",
            "user_phone": "+91 98765 43210",
            "show_id": sample_show["show_id"],
            "movie_id": sample_movie["movie_id"],
            "movie_title": sample_movie["title"],
            "movie_poster": sample_movie["poster_url"],
            "theatre_id": sample_theatre["theatre_id"],
            "theatre_name": sample_theatre["name"],
            "city": sample_theatre["city"],
            "screen_name": sample_show["screen_name"],
            "format": sample_show["format"],
            "language": sample_show["language"],
            "show_date": sample_show["show_date"],
            "show_time": sample_show["show_time"],
            "seats": [
                {"code": "E10", "tier": "premium", "price": p_prem},
                {"code": "E11", "tier": "premium", "price": p_prem},
            ],
            "seat_codes": sample_seats,
            "subtotal": subtotal,
            "convenience_fee": conv_fee,
            "tax": tax,
            "discount": 0,
            "promo_code": None,
            "total_amount": total,
            "payment_method": "UPI",
            "status": "confirmed",
            "sns_message_id": "sim-seed-booking-7k4x29",
            "sns_status": "simulated",
            "created_at": now_iso,
            "updated_at": now_iso,
        }
    ]

    notifications = [
        {
            "notification_id": "NTF-SEED-01",
            "event_type": "BOOKING_CONFIRMED",
            "recipient_email": "aarav@moviemagic.demo",
            "subject": f"Booking Confirmed: {sample_movie['title']} (MM-7K4X29)",
            "message": (
                f"Hi Aarav Mehta,\n\nYour Movie Magic tickets are confirmed!\n"
                f"Booking ID: MM-7K4X29\nMovie: {sample_movie['title']} ({sample_show['format']})\n"
                f"Theatre: {sample_theatre['name']}, {sample_theatre['city']}\n"
                f"Show: {sample_show['show_date']} at {sample_show['show_time']}\n"
                f"Seats: {', '.join(sample_seats)}\nTotal Paid: ₹{total:.2f}\n\n"
                f"Show your digital e-ticket QR at the cinema entrance. Enjoy the show!"
            ),
            "booking_id": "MM-7K4X29",
            "channel": "LOCAL_SIMULATED_SNS",
            "aws_message_id": "sim-seed-booking-7k4x29",
            "status": "simulated",
            "created_at": now_iso,
        }
    ]

    return {
        "meta": {"seeded_at": now_iso, "schema_version": 1},
        "users": users,
        "movies": movies,
        "theatres": theatres,
        "shows": shows,
        "bookings": bookings,
        "notifications": notifications,
    }


# ---------------------------------------------------------------------------
# Storage Backends: Local Demo JSON Store vs Amazon DynamoDB Store
# ---------------------------------------------------------------------------


class LocalJsonStore:
    """Thread-safe persistent JSON storage inside instance/demo_data.json."""

    mode = "demo"

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.RLock()
        self._ensure_seeded()

    def _ensure_seeded(self) -> None:
        with self._lock:
            if not self.path.exists() or self.path.stat().st_size == 0:
                seed = build_seed_data()
                self._write_locked(seed)
                logger.info("Initialized local demo database at %s", self.path)
            else:
                try:
                    data = self._read_locked()
                    required = ("users", "movies", "theatres", "shows", "bookings", "notifications")
                    if not all(k in data for k in required):
                        raise ValueError("Missing collections in demo data")
                except Exception as exc:
                    logger.warning("Re-seeding corrupted demo JSON (%s)", exc)
                    self._write_locked(build_seed_data())

    def _read_locked(self) -> Dict[str, Any]:
        with self.path.open("r", encoding="utf-8") as fh:
            return json.load(fh)

    def _write_locked(self, data: Dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = self.path.with_suffix(".json.tmp")
        with tmp_path.open("w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2, ensure_ascii=False)
        os.replace(tmp_path, self.path)

    def reset_seed(self) -> None:
        with self._lock:
            self._write_locked(build_seed_data())

    # Users
    def get_user_by_email(self, email: str) -> Optional[Dict[str, Any]]:
        email_l = email.strip().lower()
        with self._lock:
            data = self._read_locked()
            return next((copy.deepcopy(u) for u in data["users"] if u["email"].lower() == email_l), None)

    def put_user(self, user: Dict[str, Any]) -> Dict[str, Any]:
        with self._lock:
            data = self._read_locked()
            email_l = user["email"].lower()
            data["users"] = [u for u in data["users"] if u["email"].lower() != email_l]
            data["users"].append(user)
            self._write_locked(data)
            return copy.deepcopy(user)

    def list_users(self) -> List[Dict[str, Any]]:
        with self._lock:
            return copy.deepcopy(self._read_locked()["users"])

    # Movies
    def list_movies(self) -> List[Dict[str, Any]]:
        with self._lock:
            return copy.deepcopy(self._read_locked()["movies"])

    def get_movie(self, movie_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            data = self._read_locked()
            return next((copy.deepcopy(m) for m in data["movies"] if m["movie_id"] == movie_id), None)

    def put_movie(self, movie: Dict[str, Any]) -> Dict[str, Any]:
        with self._lock:
            data = self._read_locked()
            idx = next((i for i, m in enumerate(data["movies"]) if m["movie_id"] == movie["movie_id"]), None)
            if idx is None:
                data["movies"].insert(0, movie)
            else:
                data["movies"][idx] = movie
            self._write_locked(data)
            return copy.deepcopy(movie)

    def delete_movie(self, movie_id: str) -> bool:
        with self._lock:
            data = self._read_locked()
            before = len(data["movies"])
            data["movies"] = [m for m in data["movies"] if m["movie_id"] != movie_id]
            data["shows"] = [s for s in data["shows"] if s["movie_id"] != movie_id]
            if len(data["movies"]) != before:
                self._write_locked(data)
                return True
            return False

    # Theatres
    def list_theatres(self) -> List[Dict[str, Any]]:
        with self._lock:
            return copy.deepcopy(self._read_locked()["theatres"])

    def get_theatre(self, theatre_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            data = self._read_locked()
            return next((copy.deepcopy(t) for t in data["theatres"] if t["theatre_id"] == theatre_id), None)

    def put_theatre(self, theatre: Dict[str, Any]) -> Dict[str, Any]:
        with self._lock:
            data = self._read_locked()
            idx = next((i for i, t in enumerate(data["theatres"]) if t["theatre_id"] == theatre["theatre_id"]), None)
            if idx is None:
                data["theatres"].append(theatre)
            else:
                data["theatres"][idx] = theatre
            self._write_locked(data)
            return copy.deepcopy(theatre)

    def delete_theatre(self, theatre_id: str) -> bool:
        with self._lock:
            data = self._read_locked()
            before = len(data["theatres"])
            data["theatres"] = [t for t in data["theatres"] if t["theatre_id"] != theatre_id]
            data["shows"] = [s for s in data["shows"] if s["theatre_id"] != theatre_id]
            if len(data["theatres"]) != before:
                self._write_locked(data)
                return True
            return False

    # Shows
    def list_shows(self) -> List[Dict[str, Any]]:
        with self._lock:
            return copy.deepcopy(self._read_locked()["shows"])

    def get_show(self, show_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            data = self._read_locked()
            return next((copy.deepcopy(s) for s in data["shows"] if s["show_id"] == show_id), None)

    def put_show(self, show: Dict[str, Any]) -> Dict[str, Any]:
        with self._lock:
            data = self._read_locked()
            idx = next((i for i, s in enumerate(data["shows"]) if s["show_id"] == show["show_id"]), None)
            if idx is None:
                data["shows"].append(show)
            else:
                data["shows"][idx] = show
            self._write_locked(data)
            return copy.deepcopy(show)

    def delete_show(self, show_id: str) -> bool:
        with self._lock:
            data = self._read_locked()
            before = len(data["shows"])
            data["shows"] = [s for s in data["shows"] if s["show_id"] != show_id]
            if len(data["shows"]) != before:
                self._write_locked(data)
                return True
            return False

    def reserve_seats(self, show_id: str, seat_codes: List[str]) -> Tuple[bool, str, Optional[Dict[str, Any]]]:
        """Atomically lock seats on a show inside the thread lock."""
        with self._lock:
            data = self._read_locked()
            show = next((s for s in data["shows"] if s["show_id"] == show_id), None)
            if not show:
                return False, "Show not found.", None
            if show.get("status") != "active":
                return False, "This show is no longer active.", None
            already = set(show.get("booked_seats") or [])
            conflict = [sc for sc in seat_codes if sc in already]
            if conflict:
                return False, f"Seats already booked: {', '.join(conflict)}. Please choose different seats.", None
            show["booked_seats"] = sorted(list(already.union(seat_codes)))
            show["seat_version"] = int(show.get("seat_version", 1)) + 1
            self._write_locked(data)
            return True, "reserved", copy.deepcopy(show)

    def release_seats(self, show_id: str, seat_codes: List[str]) -> None:
        with self._lock:
            data = self._read_locked()
            show = next((s for s in data["shows"] if s["show_id"] == show_id), None)
            if show:
                remove_set = set(seat_codes)
                show["booked_seats"] = [sc for sc in (show.get("booked_seats") or []) if sc not in remove_set]
                show["seat_version"] = int(show.get("seat_version", 1)) + 1
                self._write_locked(data)

    # Bookings
    def list_bookings(self, user_email: Optional[str] = None) -> List[Dict[str, Any]]:
        with self._lock:
            items = copy.deepcopy(self._read_locked()["bookings"])
        if user_email:
            email_l = user_email.lower()
            items = [b for b in items if b.get("user_email", "").lower() == email_l]
        items.sort(key=lambda b: b.get("created_at", ""), reverse=True)
        return items

    def get_booking(self, booking_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            data = self._read_locked()
            return next((copy.deepcopy(b) for b in data["bookings"] if b["booking_id"] == booking_id), None)

    def put_booking(self, booking: Dict[str, Any]) -> Dict[str, Any]:
        with self._lock:
            data = self._read_locked()
            idx = next((i for i, b in enumerate(data["bookings"]) if b["booking_id"] == booking["booking_id"]), None)
            if idx is None:
                data["bookings"].insert(0, booking)
            else:
                data["bookings"][idx] = booking
            self._write_locked(data)
            return copy.deepcopy(booking)

    def delete_booking(self, booking_id: str) -> bool:
        with self._lock:
            data = self._read_locked()
            before = len(data["bookings"])
            data["bookings"] = [b for b in data["bookings"] if b["booking_id"] != booking_id]
            if len(data["bookings"]) != before:
                self._write_locked(data)
                return True
            return False

    # Notifications
    def list_notifications(self, recipient_email: Optional[str] = None) -> List[Dict[str, Any]]:
        with self._lock:
            items = copy.deepcopy(self._read_locked()["notifications"])
        if recipient_email:
            email_l = recipient_email.lower()
            items = [n for n in items if n.get("recipient_email", "").lower() == email_l]
        items.sort(key=lambda n: n.get("created_at", ""), reverse=True)
        return items

    def put_notification(self, notif: Dict[str, Any]) -> Dict[str, Any]:
        with self._lock:
            data = self._read_locked()
            data["notifications"].insert(0, notif)
            self._write_locked(data)
            return copy.deepcopy(notif)

    def status_info(self) -> Dict[str, Any]:
        with self._lock:
            data = self._read_locked()
        return {
            "mode": "demo",
            "storage_engine": "Local JSON Store (instance/demo_data.json)",
            "file_exists": self.path.exists(),
            "aws_region": AWS_REGION,
            "configured_tables": TABLE_NAMES,
            "counts": {
                "users": len(data["users"]),
                "movies": len(data["movies"]),
                "theatres": len(data["theatres"]),
                "shows": len(data["shows"]),
                "bookings": len(data["bookings"]),
                "notifications": len(data["notifications"]),
            },
        }


class DynamoDBStore:
    """
    Production AWS storage backend using Boto3's default credential chain
    (IAM Role / EC2 Instance Profile). Never accepts hardcoded keys.
    """

    mode = "aws"

    def __init__(self, region: str, table_names: Dict[str, str]) -> None:
        self.region = region
        self.table_names = table_names
        boto_cfg = BotoConfig(
            region_name=region,
            connect_timeout=4,
            read_timeout=6,
            retries={"max_attempts": 2, "mode": "standard"},
        )
        self.dynamodb = boto3.resource("dynamodb", config=boto_cfg)
        self.client = boto3.client("dynamodb", config=boto_cfg)
        self.users = self.dynamodb.Table(table_names["users"])
        self.movies = self.dynamodb.Table(table_names["movies"])
        self.theatres = self.dynamodb.Table(table_names["theatres"])
        self.shows = self.dynamodb.Table(table_names["shows"])
        self.bookings = self.dynamodb.Table(table_names["bookings"])
        self.notifications = self.dynamodb.Table(table_names["notifications"])

    def _scan_all(self, table: Any) -> List[Dict[str, Any]]:
        items: List[Dict[str, Any]] = []
        resp = table.scan()
        items.extend(resp.get("Items", []))
        while "LastEvaluatedKey" in resp:
            resp = table.scan(ExclusiveStartKey=resp["LastEvaluatedKey"])
            items.extend(resp.get("Items", []))
        return [from_decimal(i) for i in items]

    def ping(self) -> Dict[str, str]:
        statuses: Dict[str, str] = {}
        for key, tname in self.table_names.items():
            resp = self.client.describe_table(TableName=tname)
            statuses[key] = resp["Table"]["TableStatus"]
        return statuses

    def ensure_seeded_if_empty(self) -> None:
        """Populate initial catalog in DynamoDB only if Movies table is empty."""
        try:
            probe = self.movies.scan(Limit=1)
            if probe.get("Items"):
                return
            seed = build_seed_data()
            for col, table in (
                ("users", self.users),
                ("movies", self.movies),
                ("theatres", self.theatres),
                ("shows", self.shows),
                ("bookings", self.bookings),
                ("notifications", self.notifications),
            ):
                with table.batch_writer() as batch:
                    for item in seed[col]:
                        batch.put_item(Item=to_decimal(item))
            logger.info("Seeded initial Movie Magic catalog into DynamoDB tables.")
        except (ClientError, BotoCoreError) as exc:
            logger.warning("DynamoDB auto-seed skipped: %s", exc)

    def reset_seed(self) -> None:
        raise RuntimeError("Reset demo data is only available in Local Demo Mode.")

    # Users
    def get_user_by_email(self, email: str) -> Optional[Dict[str, Any]]:
        resp = self.users.get_item(Key={"email": email.strip().lower()})
        item = resp.get("Item")
        return from_decimal(item) if item else None

    def put_user(self, user: Dict[str, Any]) -> Dict[str, Any]:
        clean = copy.deepcopy(user)
        clean["email"] = clean["email"].strip().lower()
        self.users.put_item(Item=to_decimal(clean))
        return clean

    def list_users(self) -> List[Dict[str, Any]]:
        return self._scan_all(self.users)

    # Movies
    def list_movies(self) -> List[Dict[str, Any]]:
        return self._scan_all(self.movies)

    def get_movie(self, movie_id: str) -> Optional[Dict[str, Any]]:
        resp = self.movies.get_item(Key={"movie_id": movie_id})
        item = resp.get("Item")
        return from_decimal(item) if item else None

    def put_movie(self, movie: Dict[str, Any]) -> Dict[str, Any]:
        self.movies.put_item(Item=to_decimal(movie))
        return copy.deepcopy(movie)

    def delete_movie(self, movie_id: str) -> bool:
        self.movies.delete_item(Key={"movie_id": movie_id})
        for show in self.list_shows():
            if show.get("movie_id") == movie_id:
                self.shows.delete_item(Key={"show_id": show["show_id"]})
        return True

    # Theatres
    def list_theatres(self) -> List[Dict[str, Any]]:
        return self._scan_all(self.theatres)

    def get_theatre(self, theatre_id: str) -> Optional[Dict[str, Any]]:
        resp = self.theatres.get_item(Key={"theatre_id": theatre_id})
        item = resp.get("Item")
        return from_decimal(item) if item else None

    def put_theatre(self, theatre: Dict[str, Any]) -> Dict[str, Any]:
        self.theatres.put_item(Item=to_decimal(theatre))
        return copy.deepcopy(theatre)

    def delete_theatre(self, theatre_id: str) -> bool:
        self.theatres.delete_item(Key={"theatre_id": theatre_id})
        for show in self.list_shows():
            if show.get("theatre_id") == theatre_id:
                self.shows.delete_item(Key={"show_id": show["show_id"]})
        return True

    # Shows
    def list_shows(self) -> List[Dict[str, Any]]:
        return self._scan_all(self.shows)

    def get_show(self, show_id: str) -> Optional[Dict[str, Any]]:
        resp = self.shows.get_item(Key={"show_id": show_id})
        item = resp.get("Item")
        return from_decimal(item) if item else None

    def put_show(self, show: Dict[str, Any]) -> Dict[str, Any]:
        self.shows.put_item(Item=to_decimal(show))
        return copy.deepcopy(show)

    def delete_show(self, show_id: str) -> bool:
        self.shows.delete_item(Key={"show_id": show_id})
        return True

    def reserve_seats(self, show_id: str, seat_codes: List[str]) -> Tuple[bool, str, Optional[Dict[str, Any]]]:
        """Optimistic concurrency lock using seat_version ConditionExpression."""
        for _ in range(3):
            show = self.get_show(show_id)
            if not show:
                return False, "Show not found.", None
            if show.get("status") != "active":
                return False, "This show is no longer active.", None
            already = set(show.get("booked_seats") or [])
            conflict = [sc for sc in seat_codes if sc in already]
            if conflict:
                return False, f"Seats already booked: {', '.join(conflict)}. Please choose different seats.", None
            current_ver = int(show.get("seat_version", 1))
            new_booked = sorted(list(already.union(seat_codes)))
            try:
                self.shows.update_item(
                    Key={"show_id": show_id},
                    UpdateExpression="SET booked_seats = :b, seat_version = :nv",
                    ConditionExpression="attribute_not_exists(seat_version) OR seat_version = :ov",
                    ExpressionAttributeValues={
                        ":b": new_booked,
                        ":nv": current_ver + 1,
                        ":ov": current_ver,
                    },
                )
                show["booked_seats"] = new_booked
                show["seat_version"] = current_ver + 1
                return True, "reserved", show
            except ClientError as exc:
                if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                    continue
                logger.error("DynamoDB reserve_seats error: %s", exc)
                return False, "Unable to lock seats right now. Please try again.", None
        return False, "High traffic detected for this show. Please retry seat selection.", None

    def release_seats(self, show_id: str, seat_codes: List[str]) -> None:
        show = self.get_show(show_id)
        if not show:
            return
        remove_set = set(seat_codes)
        new_booked = [sc for sc in (show.get("booked_seats") or []) if sc not in remove_set]
        current_ver = int(show.get("seat_version", 1))
        try:
            self.shows.update_item(
                Key={"show_id": show_id},
                UpdateExpression="SET booked_seats = :b, seat_version = :nv",
                ExpressionAttributeValues={
                    ":b": new_booked,
                    ":nv": current_ver + 1,
                },
            )
        except ClientError as exc:
            logger.error("Failed releasing seats in DynamoDB: %s", exc)

    # Bookings
    def list_bookings(self, user_email: Optional[str] = None) -> List[Dict[str, Any]]:
        if user_email:
            try:
                resp = self.bookings.query(
                    IndexName="UserEmailIndex",
                    KeyConditionExpression="user_email = :e",
                    ExpressionAttributeValues={":e": user_email.lower()},
                    ScanIndexForward=False,
                )
                return [from_decimal(i) for i in resp.get("Items", [])]
            except ClientError as exc:
                logger.warning("UserEmailIndex query fallback to scan: %s", exc)
                items = [
                    b
                    for b in self._scan_all(self.bookings)
                    if b.get("user_email", "").lower() == user_email.lower()
                ]
                items.sort(key=lambda b: b.get("created_at", ""), reverse=True)
                return items
        items = self._scan_all(self.bookings)
        items.sort(key=lambda b: b.get("created_at", ""), reverse=True)
        return items

    def get_booking(self, booking_id: str) -> Optional[Dict[str, Any]]:
        resp = self.bookings.get_item(Key={"booking_id": booking_id})
        item = resp.get("Item")
        return from_decimal(item) if item else None

    def put_booking(self, booking: Dict[str, Any]) -> Dict[str, Any]:
        self.bookings.put_item(Item=to_decimal(booking))
        return copy.deepcopy(booking)

    def delete_booking(self, booking_id: str) -> bool:
        self.bookings.delete_item(Key={"booking_id": booking_id})
        return True

    # Notifications
    def list_notifications(self, recipient_email: Optional[str] = None) -> List[Dict[str, Any]]:
        items = self._scan_all(self.notifications)
        if recipient_email:
            items = [
                n
                for n in items
                if n.get("recipient_email", "").lower() == recipient_email.lower()
            ]
        items.sort(key=lambda n: n.get("created_at", ""), reverse=True)
        return items

    def put_notification(self, notif: Dict[str, Any]) -> Dict[str, Any]:
        self.notifications.put_item(Item=to_decimal(notif))
        return copy.deepcopy(notif)

    def status_info(self) -> Dict[str, Any]:
        table_statuses: Dict[str, str] = {}
        try:
            table_statuses = self.ping()
        except Exception as exc:
            table_statuses = {"error": str(exc)}
        return {
            "mode": "aws",
            "storage_engine": "Amazon DynamoDB (Boto3 IAM Default Chain)",
            "aws_region": self.region,
            "configured_tables": self.table_names,
            "table_statuses": table_statuses,
            "counts": {
                "users": len(self.list_users()),
                "movies": len(self.list_movies()),
                "theatres": len(self.list_theatres()),
                "shows": len(self.list_shows()),
                "bookings": len(self.list_bookings()),
                "notifications": len(self.list_notifications()),
            },
        }


# ---------------------------------------------------------------------------
# Amazon SNS Notification Service (Real AWS Publish + Local Simulation)
# ---------------------------------------------------------------------------


class NotificationService:
    def __init__(self, store: Any, mode: str, region: str, topic_arn: str) -> None:
        self.store = store
        self.mode = mode
        self.region = region
        self.topic_arn = topic_arn
        self._sns_client = None
        if mode == "aws" and topic_arn:
            boto_cfg = BotoConfig(
                region_name=region,
                connect_timeout=4,
                read_timeout=6,
                retries={"max_attempts": 2, "mode": "standard"},
            )
            self._sns_client = boto3.client("sns", config=boto_cfg)

    def send(
        self,
        event_type: str,
        recipient_email: str,
        subject: str,
        message: str,
        booking_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        notif_id = f"NTF-{uuid.uuid4().hex[:8].upper()}"
        created_at = utc_now_iso()
        status = "simulated"
        channel = "LOCAL_SIMULATED_SNS"
        aws_message_id = f"sim-{uuid.uuid4().hex[:12]}"

        if self._sns_client and self.topic_arn:
            try:
                resp = self._sns_client.publish(
                    TopicArn=self.topic_arn,
                    Subject=subject[:100],
                    Message=message,
                    MessageAttributes={
                        "event_type": {"DataType": "String", "StringValue": event_type},
                        "recipient_email": {"DataType": "String", "StringValue": recipient_email},
                        "booking_id": {"DataType": "String", "StringValue": booking_id or "N/A"},
                    },
                )
                aws_message_id = resp.get("MessageId", "")
                status = "delivered"
                channel = "SNS_EMAIL"
                logger.info("SNS notification delivered (%s): %s", event_type, aws_message_id)
            except (ClientError, BotoCoreError, NoCredentialsError) as exc:
                logger.error("SNS publish failed: %s", exc)
                status = "failed"
                channel = "SNS_EMAIL"
                aws_message_id = f"err:{exc.__class__.__name__}"
        else:
            logger.info(
                "[SIMULATED SNS] event=%s to=%s subject=%r id=%s",
                event_type,
                recipient_email,
                subject,
                aws_message_id,
            )

        record = {
            "notification_id": notif_id,
            "event_type": event_type,
            "recipient_email": recipient_email,
            "subject": subject,
            "message": message,
            "booking_id": booking_id,
            "channel": channel,
            "aws_message_id": aws_message_id,
            "status": status,
            "created_at": created_at,
        }
        try:
            self.store.put_notification(record)
        except Exception as exc:
            logger.error("Failed persisting notification log: %s", exc)
        return record

    def subscribe_email(self, email: str) -> Dict[str, Any]:
        if self._sns_client and self.topic_arn:
            try:
                resp = self._sns_client.subscribe(
                    TopicArn=self.topic_arn,
                    Protocol="email",
                    Endpoint=email,
                    ReturnSubscriptionArn=True,
                )
                return {
                    "status": "pending_confirmation",
                    "subscription_arn": resp.get("SubscriptionArn", "pending"),
                    "message": "Check your inbox to confirm your AWS SNS subscription.",
                }
            except (ClientError, BotoCoreError) as exc:
                logger.warning("SNS subscribe failed: %s", exc)
                return {"status": "failed", "subscription_arn": "", "message": str(exc)}
        return {
            "status": "simulated",
            "subscription_arn": f"simulated:{uuid.uuid4().hex[:8]}",
            "message": "Email registered for simulated SNS notifications (Local Demo Mode).",
        }


def init_backend() -> Tuple[Any, NotificationService, str]:
    """Select AWS DynamoDB+SNS mode or graceful Local Demo Mode."""
    fallback_reason = ""
    if APP_MODE_CONFIG in ("aws", "auto"):
        try:
            boto_session = boto3.Session(region_name=AWS_REGION)
            creds = boto_session.get_credentials()
            if creds is not None:
                dynamo = DynamoDBStore(AWS_REGION, TABLE_NAMES)
                statuses = dynamo.ping()
                if all(s == "ACTIVE" for s in statuses.values()):
                    dynamo.ensure_seeded_if_empty()
                    notifier = NotificationService(dynamo, "aws", AWS_REGION, SNS_TOPIC_ARN)
                    logger.info("Started Movie Magic in AWS Mode (region=%s).", AWS_REGION)
                    return dynamo, notifier, ""
                fallback_reason = f"DynamoDB tables not ACTIVE: {statuses}"
            else:
                fallback_reason = "No IAM role or AWS credentials found in default chain."
        except Exception as exc:
            fallback_reason = f"AWS initialization fallback ({exc.__class__.__name__}): {exc}"
            if APP_MODE_CONFIG == "aws":
                logger.error("APP_MODE=aws requested, but AWS failed: %s", fallback_reason)
    else:
        fallback_reason = "APP_MODE explicitly set to demo."

    if APP_MODE_CONFIG == "aws":
        logger.warning(
            "Falling back to Local Demo Mode to keep app operational. Reason: %s",
            fallback_reason,
        )
    else:
        logger.info("Started Movie Magic in Local Demo Mode (%s).", fallback_reason)

    local_store = LocalJsonStore(DEMO_DATA_FILE)
    notifier = NotificationService(local_store, "demo", AWS_REGION, SNS_TOPIC_ARN)
    return local_store, notifier, fallback_reason


store, notifier, BACKEND_MODE_NOTE = init_backend()

# ---------------------------------------------------------------------------
# Auth & Security Helpers
# ---------------------------------------------------------------------------


def current_user() -> Optional[Dict[str, Any]]:
    email = session.get("user_email")
    if not email:
        return None
    try:
        user = store.get_user_by_email(email)
        return sanitize_user(user)
    except Exception as exc:
        logger.error("Failed loading current user: %s", exc)
        return None


def login_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        user = current_user()
        if not user:
            if request.path.startswith("/api/"):
                return jsonify({"error": "Authentication required. Please sign in."}), 401
            return redirect(url_for("auth_page", next=request.path))
        return fn(*args, **kwargs)

    return wrapper


def admin_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        user = current_user()
        if not user:
            if request.path.startswith("/api/"):
                return jsonify({"error": "Authentication required."}), 401
            return redirect(url_for("auth_page", next=request.path))
        if user.get("role") != "admin":
            if request.path.startswith("/api/"):
                return jsonify({"error": "Admin privileges required."}), 403
            return render_template("error.html", code=403, message="Admin access required to view the Cinema Console."), 403
        return fn(*args, **kwargs)

    return wrapper


@app.context_processor
def inject_globals() -> Dict[str, Any]:
    return {
        "app_mode": store.mode,
        "aws_region": AWS_REGION,
        "sns_configured": bool(SNS_TOPIC_ARN) and store.mode == "aws",
        "current_user": current_user(),
        "available_cities": get_available_cities(),
        "current_year": datetime.now().year,
    }


@app.after_request
def add_security_headers(resp):
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["X-Frame-Options"] = "SAMEORIGIN"
    resp.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    return resp


def get_available_cities() -> List[str]:
    try:
        cities = {t["city"] for t in store.list_theatres() if t.get("city")}
        return sorted(cities) if cities else CITIES_DEFAULT
    except Exception:
        return CITIES_DEFAULT


def enrich_show(show: Dict[str, Any], movies_by_id: Dict[str, Any], theatres_by_id: Dict[str, Any]) -> Dict[str, Any]:
    item = compute_show_summary(show)
    movie = movies_by_id.get(show.get("movie_id"))
    theatre = theatres_by_id.get(show.get("theatre_id"))
    item["movie_title"] = movie["title"] if movie else show.get("movie_id")
    item["movie_poster"] = movie.get("poster_url", "") if movie else ""
    item["theatre_name"] = theatre["name"] if theatre else show.get("theatre_id")
    item["theatre_area"] = theatre.get("area", "") if theatre else ""
    item["theatre_address"] = theatre.get("address", "") if theatre else ""
    return item


# ---------------------------------------------------------------------------
# Frontend Page Routes
# ---------------------------------------------------------------------------


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/movies/<movie_id>")
def movie_detail(movie_id: str):
    movie = store.get_movie(movie_id)
    if not movie:
        return render_template("error.html", code=404, message="We couldn't find that movie."), 404
    return render_template("movie_detail.html", movie=movie)


@app.route("/book/<show_id>")
def seat_selection(show_id: str):
    show = store.get_show(show_id)
    if not show:
        return render_template("error.html", code=404, message="That showtime no longer exists."), 404
    movie = store.get_movie(show["movie_id"])
    theatre = store.get_theatre(show["theatre_id"])
    if not movie or not theatre:
        return render_template("error.html", code=404, message="Show details are incomplete."), 404
    return render_template(
        "seat_selection.html",
        show=compute_show_summary(show),
        movie=movie,
        theatre=theatre,
        promos=PROMO_CODES,
    )


@app.route("/ticket/<booking_id>")
@login_required
def ticket_page(booking_id: str):
    user = current_user()
    booking = store.get_booking(booking_id)
    if not booking:
        return render_template("error.html", code=404, message="Booking not found."), 404
    if user["role"] != "admin" and booking["user_email"].lower() != user["email"].lower():
        return render_template("error.html", code=403, message="You do not have permission to view this ticket."), 403
    notif = next(
        (n for n in store.list_notifications(booking["user_email"]) if n.get("booking_id") == booking_id),
        None,
    )
    qr_matrix = build_qr_matrix(f"MOVIEMAGIC|{booking_id}|{booking['show_id']}|{','.join(booking['seat_codes'])}")
    return render_template(
        "ticket.html",
        booking=booking,
        notification=notif,
        qr_matrix=qr_matrix,
    )


@app.route("/bookings")
@login_required
def my_bookings():
    return render_template("my_bookings.html")


@app.route("/auth")
@app.route("/login")
@app.route("/register")
def auth_page():
    if current_user() and request.args.get("force") != "1":
        return redirect(request.args.get("next") or url_for("index"))
    initial_tab = "register" if request.path == "/register" else "login"
    return render_template("auth.html", initial_tab=initial_tab)


@app.route("/admin")
@admin_required
def admin_page():
    return render_template("admin.html")


@app.errorhandler(404)
def not_found(e):
    if request.path.startswith("/api/"):
        return jsonify({"error": "Endpoint not found."}), 404
    return render_template("error.html", code=404, message="Page not found."), 404


@app.errorhandler(500)
def server_error(e):
    logger.exception("Unhandled server error: %s", e)
    if request.path.startswith("/api/"):
        return jsonify({"error": "Internal server error. Please try again."}), 500
    return render_template("error.html", code=500, message="Something went wrong on our side."), 500


# ---------------------------------------------------------------------------
# REST API: Health & AWS Diagnostics
# ---------------------------------------------------------------------------


@app.route("/api/health", methods=["GET"])
def api_health():
    try:
        info = store.status_info()
        info["app"] = "Movie Magic - Smart Movie Ticket Booking System"
        info["sns_mode"] = "aws" if (store.mode == "aws" and SNS_TOPIC_ARN) else "simulated"
        info["sns_topic_arn"] = SNS_TOPIC_ARN or "Not configured (Local simulation active)"
        info["mode_note"] = BACKEND_MODE_NOTE
        info["timestamp"] = utc_now_iso()
        return jsonify(info)
    except Exception as exc:
        logger.error("Health check error: %s", exc)
        return jsonify({"status": "degraded", "error": str(exc)}), 500


# ---------------------------------------------------------------------------
# REST API: Authentication & Profile
# ---------------------------------------------------------------------------


@app.route("/api/auth/register", methods=["POST"])
def api_register():
    payload = request.get_json(silent=True) or {}
    full_name = str(payload.get("full_name", "")).strip()
    email = str(payload.get("email", "")).strip().lower()
    phone = str(payload.get("phone", "")).strip()
    password = str(payload.get("password", ""))
    preferred_city = str(payload.get("preferred_city", "Mumbai")).strip() or "Mumbai"

    if len(full_name) < 2:
        return jsonify({"error": "Please enter your full name (at least 2 characters)."}), 400
    if not EMAIL_RE.match(email):
        return jsonify({"error": "Please enter a valid email address."}), 400
    if phone and not PHONE_RE.match(phone):
        return jsonify({"error": "Please enter a valid phone number."}), 400
    if len(password) < 6:
        return jsonify({"error": "Password must be at least 6 characters long."}), 400

    try:
        if store.get_user_by_email(email):
            return jsonify({"error": "An account with this email already exists."}), 409

        sub_result = notifier.subscribe_email(email)
        new_user = {
            "user_id": f"USR-{uuid.uuid4().hex[:8].upper()}",
            "email": email,
            "full_name": full_name,
            "phone": phone,
            "preferred_city": preferred_city,
            "password_hash": generate_password_hash(password),
            "role": "user",
            "sns_subscription_arn": sub_result.get("subscription_arn", ""),
            "created_at": utc_now_iso(),
        }
        store.put_user(new_user)

        notifier.send(
            event_type="USER_REGISTERED",
            recipient_email=email,
            subject="Welcome to Movie Magic — Ready for Showtime!",
            message=(
                f"Hi {full_name},\n\nWelcome to Movie Magic! Your account is active.\n"
                f"Preferred City: {preferred_city}\n"
                f"SNS Alert Status: {sub_result.get('message')}\n\n"
                f"Use promo code FIRST100 to save ₹100 on your first booking above ₹500!"
            ),
        )

        session.permanent = True
        session["user_email"] = email
        return jsonify(
            {
                "message": "Account created successfully!",
                "user": sanitize_user(new_user),
                "sns_subscription": sub_result,
            }
        ), 201
    except (ClientError, BotoCoreError) as exc:
        logger.error("AWS error during register: %s", exc)
        return jsonify({"error": "Cloud database error during registration. Please try again."}), 502


@app.route("/api/auth/login", methods=["POST"])
def api_login():
    payload = request.get_json(silent=True) or {}
    email = str(payload.get("email", "")).strip().lower()
    password = str(payload.get("password", ""))
    if not email or not password:
        return jsonify({"error": "Email and password are required."}), 400
    try:
        user = store.get_user_by_email(email)
        if not user or not check_password_hash(user.get("password_hash", ""), password):
            return jsonify({"error": "Invalid email or password."}), 401
        session.permanent = True
        session["user_email"] = user["email"].lower()
        return jsonify({"message": "Signed in successfully.", "user": sanitize_user(user)})
    except (ClientError, BotoCoreError) as exc:
        logger.error("AWS error during login: %s", exc)
        return jsonify({"error": "Unable to verify credentials right now."}), 502


@app.route("/api/auth/logout", methods=["POST"])
def api_logout():
    session.clear()
    return jsonify({"message": "Signed out successfully."})


@app.route("/api/auth/me", methods=["GET"])
def api_me():
    user = current_user()
    if not user:
        return jsonify({"authenticated": False, "user": None})
    return jsonify({"authenticated": True, "user": user})


@app.route("/api/auth/profile", methods=["PUT"])
@login_required
def api_update_profile():
    user_email = session["user_email"]
    user = store.get_user_by_email(user_email)
    if not user:
        return jsonify({"error": "User not found."}), 404
    payload = request.get_json(silent=True) or {}
    full_name = str(payload.get("full_name", user["full_name"])).strip()
    phone = str(payload.get("phone", user.get("phone", ""))).strip()
    preferred_city = str(payload.get("preferred_city", user.get("preferred_city", "Mumbai"))).strip()
    if len(full_name) < 2:
        return jsonify({"error": "Name must be at least 2 characters."}), 400
    if phone and not PHONE_RE.match(phone):
        return jsonify({"error": "Invalid phone number."}), 400
    user["full_name"] = full_name
    user["phone"] = phone
    user["preferred_city"] = preferred_city
    store.put_user(user)
    return jsonify({"message": "Profile updated.", "user": sanitize_user(user)})


# ---------------------------------------------------------------------------
# REST API: Public Discovery (Cities, Movies, Theatres, Shows, Promo)
# ---------------------------------------------------------------------------


@app.route("/api/cities", methods=["GET"])
def api_cities():
    return jsonify({"cities": get_available_cities()})


@app.route("/api/movies", methods=["GET"])
def api_movies():
    q = request.args.get("q", "").strip().lower()
    city = request.args.get("city", "").strip()
    genre = request.args.get("genre", "").strip().lower()
    language = request.args.get("language", "").strip().lower()
    fmt = request.args.get("format", "").strip().lower()
    status = request.args.get("status", "").strip().lower()
    sort_by = request.args.get("sort", "rating").strip().lower()

    movies = store.list_movies()
    shows = store.list_shows()
    today_str = date.today().isoformat()

    # Track movies that actually have active shows in the requested city
    city_movie_ids = None
    if city and city.lower() != "all":
        city_movie_ids = {
            s["movie_id"]
            for s in shows
            if s.get("city", "").lower() == city.lower()
            and s.get("status") == "active"
            and s.get("show_date", "") >= today_str
        }

    # Count upcoming shows per movie
    show_counts: Dict[str, int] = {}
    for s in shows:
        if s.get("status") == "active" and s.get("show_date", "") >= today_str:
            if not city or city.lower() == "all" or s.get("city", "").lower() == city.lower():
                show_counts[s["movie_id"]] = show_counts.get(s["movie_id"], 0) + 1

    filtered = []
    for m in movies:
        if status and status != "all" and m.get("status", "").lower() != status:
            continue
        if q:
            haystack = " ".join(
                [
                    m.get("title", ""),
                    m.get("tagline", ""),
                    m.get("director", ""),
                    m.get("language", ""),
                    " ".join(m.get("genres") or []),
                    " ".join(m.get("cast") or []),
                ]
            ).lower()
            if q not in haystack:
                continue
        if genre and genre != "all":
            if genre not in [g.lower() for g in (m.get("genres") or [])]:
                continue
        if language and language != "all":
            langs = [l.lower() for l in (m.get("languages_available") or [m.get("language", "")])]
            if language not in langs:
                continue
        if fmt and fmt != "all":
            if fmt not in [f.lower() for f in (m.get("formats") or [])]:
                continue
        if city_movie_ids is not None and m.get("status") == "now_showing":
            if m["movie_id"] not in city_movie_ids:
                continue
        enriched = copy.deepcopy(m)
        enriched["upcoming_shows"] = show_counts.get(m["movie_id"], 0)
        filtered.append(enriched)

    if sort_by == "rating":
        filtered.sort(key=lambda x: float(x.get("rating", 0)), reverse=True)
    elif sort_by == "votes":
        filtered.sort(key=lambda x: int(x.get("votes", 0)), reverse=True)
    elif sort_by == "newest":
        filtered.sort(key=lambda x: x.get("release_date", ""), reverse=True)
    elif sort_by == "title":
        filtered.sort(key=lambda x: x.get("title", "").lower())

    all_genres = sorted({g for m in movies for g in (m.get("genres") or [])})
    all_languages = sorted({l for m in movies for l in (m.get("languages_available") or [m.get("language", "")]) if l})
    all_formats = sorted({f for m in movies for f in (m.get("formats") or [])})

    return jsonify(
        {
            "movies": filtered,
            "facets": {
                "genres": all_genres,
                "languages": all_languages,
                "formats": all_formats,
                "cities": get_available_cities(),
            },
        }
    )


@app.route("/api/movies/<movie_id>", methods=["GET"])
def api_movie_detail(movie_id: str):
    movie = store.get_movie(movie_id)
    if not movie:
        return jsonify({"error": "Movie not found."}), 404
    return jsonify({"movie": movie})


@app.route("/api/movies/<movie_id>/shows", methods=["GET"])
def api_movie_shows(movie_id: str):
    movie = store.get_movie(movie_id)
    if not movie:
        return jsonify({"error": "Movie not found."}), 404

    city = request.args.get("city", "").strip()
    show_date = request.args.get("date", "").strip()
    fmt = request.args.get("format", "").strip()
    today_str = date.today().isoformat()

    theatres = {t["theatre_id"]: t for t in store.list_theatres()}
    all_shows = [
        s
        for s in store.list_shows()
        if s.get("movie_id") == movie_id and s.get("status") == "active" and s.get("show_date", "") >= today_str
    ]
    if city and city.lower() != "all":
        all_shows = [s for s in all_shows if s.get("city", "").lower() == city.lower()]

    available_dates = sorted({s["show_date"] for s in all_shows})
    selected_date = show_date if show_date in available_dates else (available_dates[0] if available_dates else "")

    day_shows = [s for s in all_shows if (not selected_date or s["show_date"] == selected_date)]
    if fmt and fmt.lower() != "all":
        day_shows = [s for s in day_shows if s.get("format", "").lower() == fmt.lower()]

    grouped: Dict[str, Dict[str, Any]] = {}
    for s in day_shows:
        tid = s["theatre_id"]
        theatre = theatres.get(tid)
        if not theatre:
            continue
        if tid not in grouped:
            grouped[tid] = {
                "theatre": theatre,
                "shows": [],
            }
        grouped[tid]["shows"].append(compute_show_summary(s))

    theatre_list = list(grouped.values())
    for entry in theatre_list:
        entry["shows"].sort(key=lambda x: x["show_time"])
    theatre_list.sort(key=lambda x: x["theatre"]["name"])

    return jsonify(
        {
            "movie": movie,
            "available_dates": available_dates,
            "selected_date": selected_date,
            "theatres": theatre_list,
        }
    )


@app.route("/api/theatres", methods=["GET"])
def api_theatres():
    city = request.args.get("city", "").strip()
    theatres = store.list_theatres()
    if city and city.lower() != "all":
        theatres = [t for t in theatres if t.get("city", "").lower() == city.lower()]
    return jsonify({"theatres": theatres})


@app.route("/api/shows/<show_id>", methods=["GET"])
def api_show_detail(show_id: str):
    show = store.get_show(show_id)
    if not show:
        return jsonify({"error": "Show not found."}), 404
    movie = store.get_movie(show["movie_id"])
    theatre = store.get_theatre(show["theatre_id"])
    layout = generate_seat_map(show)
    return jsonify(
        {
            "show": compute_show_summary(show),
            "movie": movie,
            "theatre": theatre,
            "seat_map": layout,
            "max_seats": MAX_SEATS_PER_BOOKING,
        }
    )


@app.route("/api/promo/validate", methods=["POST"])
def api_validate_promo():
    payload = request.get_json(silent=True) or {}
    code = str(payload.get("code", "")).strip()
    try:
        subtotal = float(payload.get("subtotal", 0))
    except (TypeError, ValueError):
        return jsonify({"error": "Invalid subtotal."}), 400
    normalized, discount, message = calculate_promo_discount(code, subtotal)
    if not normalized:
        return jsonify({"valid": False, "error": message or "Invalid promo code."}), 400
    return jsonify(
        {
            "valid": True,
            "code": normalized,
            "discount": discount,
            "message": message,
        }
    )


# ---------------------------------------------------------------------------
# REST API: Bookings (CRUD) & Notifications
# ---------------------------------------------------------------------------


@app.route("/api/bookings", methods=["POST"])
@login_required
def api_create_booking():
    user = current_user()
    payload = request.get_json(silent=True) or {}
    show_id = str(payload.get("show_id", "")).strip()
    raw_seats = payload.get("seats") or []
    promo_code = str(payload.get("promo_code", "")).strip() or None
    payment_method = str(payload.get("payment_method", "UPI")).strip() or "UPI"
    if payment_method not in ("UPI", "Credit/Debit Card", "Net Banking", "Wallet"):
        payment_method = "UPI"

    if not show_id:
        return jsonify({"error": "Show ID is required."}), 400
    if not isinstance(raw_seats, list) or not raw_seats:
        return jsonify({"error": "Please select at least one seat."}), 400

    seat_codes = sorted({str(s).strip().upper() for s in raw_seats if str(s).strip()})
    if len(seat_codes) > MAX_SEATS_PER_BOOKING:
        return jsonify({"error": f"You can book at most {MAX_SEATS_PER_BOOKING} seats per transaction."}), 400

    show = store.get_show(show_id)
    if not show:
        return jsonify({"error": "Show not found."}), 404
    if show.get("status") != "active":
        return jsonify({"error": "This show has been cancelled or is unavailable."}), 400

    movie = store.get_movie(show["movie_id"])
    theatre = store.get_theatre(show["theatre_id"])
    if not movie or not theatre:
        return jsonify({"error": "Show metadata is incomplete."}), 404

    layout = generate_seat_map(show)
    seat_lookup = {
        seat["code"]: {"code": seat["code"], "tier": seat["tier"], "price": seat["price"]}
        for row in layout["rows"]
        for seat in row["seats"]
    }
    invalid_seats = [sc for sc in seat_codes if sc not in seat_lookup]
    if invalid_seats:
        return jsonify({"error": f"Invalid seat codes: {', '.join(invalid_seats)}."}), 400

    # Atomic seat reservation (thread-locked JSON or DynamoDB conditional update)
    ok, msg, _updated_show = store.reserve_seats(show_id, seat_codes)
    if not ok:
        return jsonify({"error": msg}), 409

    # Server-side authoritative pricing calculation
    seat_details = [seat_lookup[sc] for sc in seat_codes]
    subtotal = round(sum(item["price"] for item in seat_details), 2)
    convenience_fee = round(CONVENIENCE_FEE_PER_SEAT * len(seat_details), 2)
    tax = round(convenience_fee * GST_RATE, 2)
    applied_promo, discount, _promo_msg = calculate_promo_discount(promo_code, subtotal)
    total_amount = round(max(0.0, subtotal + convenience_fee + tax - discount), 2)

    booking_id = f"MM-{uuid.uuid4().hex[:6].upper()}"
    now_iso = utc_now_iso()

    email_subject = f"Booking Confirmed: {movie['title']} ({booking_id})"
    email_body = (
        f"Hi {user['full_name']},\n\n"
        f"Your Movie Magic ticket booking is CONFIRMED!\n"
        f"------------------------------------------\n"
        f"Booking ID : {booking_id}\n"
        f"Movie      : {movie['title']} ({show['format']} | {show['language']})\n"
        f"Theatre    : {theatre['name']}, {theatre['area']}, {theatre['city']}\n"
        f"Screen     : {show['screen_name']}\n"
        f"Show Time  : {show['show_date']} at {show['show_time']}\n"
        f"Seats      : {', '.join(seat_codes)}\n"
        f"Subtotal   : ₹{subtotal:.2f}\n"
        f"Conv. Fee  : ₹{convenience_fee:.2f} (GST ₹{tax:.2f})\n"
        f"Discount   : -₹{discount:.2f}" + (f" ({applied_promo})" if applied_promo else "") + "\n"
        f"Total Paid : ₹{total_amount:.2f} via {payment_method}\n"
        f"------------------------------------------\n\n"
        f"Present your digital e-ticket QR code at the cinema entrance.\n"
        f"Thank you for booking with Movie Magic!"
    )

    try:
        notif = notifier.send(
            event_type="BOOKING_CONFIRMED",
            recipient_email=user["email"],
            subject=email_subject,
            message=email_body,
            booking_id=booking_id,
        )

        booking = {
            "booking_id": booking_id,
            "user_email": user["email"].lower(),
            "user_name": user["full_name"],
            "user_phone": user.get("phone", ""),
            "show_id": show_id,
            "movie_id": movie["movie_id"],
            "movie_title": movie["title"],
            "movie_poster": movie.get("poster_url", ""),
            "theatre_id": theatre["theatre_id"],
            "theatre_name": theatre["name"],
            "city": theatre["city"],
            "screen_name": show["screen_name"],
            "format": show["format"],
            "language": show["language"],
            "show_date": show["show_date"],
            "show_time": show["show_time"],
            "seats": seat_details,
            "seat_codes": seat_codes,
            "subtotal": subtotal,
            "convenience_fee": convenience_fee,
            "tax": tax,
            "discount": discount,
            "promo_code": applied_promo,
            "total_amount": total_amount,
            "payment_method": payment_method,
            "status": "confirmed",
            "sns_message_id": notif["aws_message_id"],
            "sns_status": notif["status"],
            "created_at": now_iso,
            "updated_at": now_iso,
        }
        store.put_booking(booking)
        return jsonify(
            {
                "message": "Booking confirmed! Confirmation email dispatched via SNS.",
                "booking": booking,
                "notification": notif,
            }
        ), 201
    except Exception as exc:
        logger.exception("Booking failed after seat lock; rolling back seats: %s", exc)
        store.release_seats(show_id, seat_codes)
        return jsonify({"error": "Failed to complete booking. Seats were released; please retry."}), 500


@app.route("/api/bookings", methods=["GET"])
@login_required
def api_list_bookings():
    user = current_user()
    show_all = request.args.get("all") == "1" and user["role"] == "admin"
    bookings = store.list_bookings(None if show_all else user["email"])
    return jsonify({"bookings": bookings})


@app.route("/api/bookings/<booking_id>", methods=["GET"])
@login_required
def api_get_booking(booking_id: str):
    user = current_user()
    booking = store.get_booking(booking_id)
    if not booking:
        return jsonify({"error": "Booking not found."}), 404
    if user["role"] != "admin" and booking["user_email"].lower() != user["email"].lower():
        return jsonify({"error": "Access denied."}), 403
    return jsonify({"booking": booking})


@app.route("/api/bookings/<booking_id>/cancel", methods=["POST"])
@login_required
def api_cancel_booking(booking_id: str):
    user = current_user()
    booking = store.get_booking(booking_id)
    if not booking:
        return jsonify({"error": "Booking not found."}), 404
    if user["role"] != "admin" and booking["user_email"].lower() != user["email"].lower():
        return jsonify({"error": "Access denied."}), 403
    if booking.get("status") == "cancelled":
        return jsonify({"error": "Booking is already cancelled."}), 400

    # Release seats atomically and update booking record
    store.release_seats(booking["show_id"], booking.get("seat_codes") or [])
    booking["status"] = "cancelled"
    booking["updated_at"] = utc_now_iso()

    notif = notifier.send(
        event_type="BOOKING_CANCELLED",
        recipient_email=booking["user_email"],
        subject=f"Booking Cancelled: {booking['movie_title']} ({booking_id})",
        message=(
            f"Hi {booking['user_name']},\n\n"
            f"Your Movie Magic booking {booking_id} for {booking['movie_title']} "
            f"at {booking['theatre_name']} on {booking['show_date']} ({booking['show_time']}) "
            f"has been CANCELLED.\n"
            f"Released Seats: {', '.join(booking.get('seat_codes') or [])}\n"
            f"Refund Initiated: ₹{float(booking.get('total_amount', 0)):.2f} "
            f"back to {booking.get('payment_method', 'original source')}.\n\n"
            f"We hope to see you at the movies soon!"
        ),
        booking_id=booking_id,
    )
    booking["sns_status"] = notif["status"]
    store.put_booking(booking)
    return jsonify(
        {
            "message": "Booking cancelled and seats released.",
            "booking": booking,
            "notification": notif,
        }
    )


@app.route("/api/bookings/<booking_id>", methods=["DELETE"])
@login_required
def api_delete_booking(booking_id: str):
    user = current_user()
    booking = store.get_booking(booking_id)
    if not booking:
        return jsonify({"error": "Booking not found."}), 404
    if user["role"] != "admin" and booking["user_email"].lower() != user["email"].lower():
        return jsonify({"error": "Access denied."}), 403
    if booking.get("status") != "cancelled" and user["role"] != "admin":
        return jsonify({"error": "Cancel the booking before removing it from history."}), 400
    if booking.get("status") == "confirmed":
        store.release_seats(booking["show_id"], booking.get("seat_codes") or [])
    store.delete_booking(booking_id)
    return jsonify({"message": "Booking record deleted."})


@app.route("/api/notifications", methods=["GET"])
@login_required
def api_notifications():
    user = current_user()
    show_all = request.args.get("all") == "1" and user["role"] == "admin"
    items = store.list_notifications(None if show_all else user["email"])
    return jsonify({"notifications": items})


# ---------------------------------------------------------------------------
# REST API: Admin Cinema Management Console (Full CRUD)
# ---------------------------------------------------------------------------


@app.route("/api/admin/stats", methods=["GET"])
@admin_required
def api_admin_stats():
    movies = store.list_movies()
    theatres = store.list_theatres()
    shows = store.list_shows()
    bookings = store.list_bookings()
    users = store.list_users()
    notifications = store.list_notifications()

    confirmed = [b for b in bookings if b.get("status") == "confirmed"]
    cancelled = [b for b in bookings if b.get("status") == "cancelled"]
    total_revenue = round(sum(float(b.get("total_amount", 0)) for b in confirmed), 2)
    tickets_sold = sum(len(b.get("seat_codes") or []) for b in confirmed)

    rev_by_movie: Dict[str, Dict[str, Any]] = {}
    for b in confirmed:
        title = b.get("movie_title", "Unknown")
        entry = rev_by_movie.setdefault(title, {"title": title, "revenue": 0.0, "tickets": 0})
        entry["revenue"] = round(entry["revenue"] + float(b.get("total_amount", 0)), 2)
        entry["tickets"] += len(b.get("seat_codes") or [])
    top_movies = sorted(rev_by_movie.values(), key=lambda x: x["revenue"], reverse=True)[:5]

    rev_by_city: Dict[str, float] = {}
    for b in confirmed:
        c = b.get("city", "Other")
        rev_by_city[c] = round(rev_by_city.get(c, 0.0) + float(b.get("total_amount", 0)), 2)

    return jsonify(
        {
            "kpis": {
                "total_revenue": total_revenue,
                "confirmed_bookings": len(confirmed),
                "cancelled_bookings": len(cancelled),
                "tickets_sold": tickets_sold,
                "total_movies": len(movies),
                "active_shows": sum(1 for s in shows if s.get("status") == "active"),
                "total_theatres": len(theatres),
                "total_users": len(users),
                "notifications_sent": len(notifications),
            },
            "top_movies": top_movies,
            "revenue_by_city": [{"city": k, "revenue": v} for k, v in sorted(rev_by_city.items())],
            "aws_status": store.status_info(),
            "sns_status": {
                "mode": "aws" if (store.mode == "aws" and SNS_TOPIC_ARN) else "simulated",
                "topic_arn": SNS_TOPIC_ARN or "Not configured (simulated locally)",
            },
            "mode_note": BACKEND_MODE_NOTE,
        }
    )


@app.route("/api/admin/movies", methods=["POST"])
@admin_required
def api_admin_create_movie():
    payload = request.get_json(silent=True) or {}
    title = str(payload.get("title", "")).strip()
    if not title:
        return jsonify({"error": "Movie title is required."}), 400
    genres = payload.get("genres") or ["Drama"]
    if isinstance(genres, str):
        genres = [g.strip() for g in genres.split(",") if g.strip()]
    formats = payload.get("formats") or ["2D"]
    if isinstance(formats, str):
        formats = [f.strip() for f in formats.split(",") if f.strip()]
    cast = payload.get("cast") or []
    if isinstance(cast, str):
        cast = [c.strip() for c in cast.split(",") if c.strip()]

    movie = {
        "movie_id": f"MOV-{uuid.uuid4().hex[:6].upper()}",
        "title": title,
        "tagline": str(payload.get("tagline", "")).strip(),
        "synopsis": str(payload.get("synopsis", "")).strip() or "Experience it on the big screen.",
        "genres": genres,
        "language": str(payload.get("language", "English")).strip() or "English",
        "languages_available": [str(payload.get("language", "English")).strip() or "English"],
        "formats": formats,
        "duration_min": max(60, min(260, int(payload.get("duration_min") or 125))),
        "certificate": str(payload.get("certificate", "UA")).strip().upper() or "UA",
        "rating": max(1.0, min(5.0, float(payload.get("rating") or 4.5))),
        "votes": int(payload.get("votes") or 100),
        "release_date": str(payload.get("release_date", date.today().isoformat())).strip(),
        "director": str(payload.get("director", "TBA")).strip() or "TBA",
        "cast": cast,
        "poster_url": str(payload.get("poster_url", "/static/images/poster-solaris.svg")).strip()
        or "/static/images/poster-solaris.svg",
        "accent_color": str(payload.get("accent_color", "#E50914")).strip() or "#E50914",
        "status": str(payload.get("status", "now_showing")).strip() or "now_showing",
        "featured": bool(payload.get("featured", False)),
    }
    store.put_movie(movie)
    return jsonify({"message": f"Movie '{title}' added.", "movie": movie}), 201


@app.route("/api/admin/movies/<movie_id>", methods=["PUT"])
@admin_required
def api_admin_update_movie(movie_id: str):
    movie = store.get_movie(movie_id)
    if not movie:
        return jsonify({"error": "Movie not found."}), 404
    payload = request.get_json(silent=True) or {}
    for field in ("title", "tagline", "synopsis", "language", "certificate", "release_date", "director", "poster_url", "accent_color", "status"):
        if field in payload and payload[field] is not None:
            movie[field] = str(payload[field]).strip()
    if "genres" in payload:
        g = payload["genres"]
        movie["genres"] = [x.strip() for x in g.split(",") if x.strip()] if isinstance(g, str) else list(g)
    if "formats" in payload:
        f = payload["formats"]
        movie["formats"] = [x.strip() for x in f.split(",") if x.strip()] if isinstance(f, str) else list(f)
    if "cast" in payload:
        c = payload["cast"]
        movie["cast"] = [x.strip() for x in c.split(",") if x.strip()] if isinstance(c, str) else list(c)
    if "duration_min" in payload:
        movie["duration_min"] = max(60, min(260, int(payload["duration_min"])))
    if "rating" in payload:
        movie["rating"] = max(1.0, min(5.0, float(payload["rating"])))
    if "featured" in payload:
        movie["featured"] = bool(payload["featured"])
    store.put_movie(movie)
    return jsonify({"message": "Movie updated.", "movie": movie})


@app.route("/api/admin/movies/<movie_id>", methods=["DELETE"])
@admin_required
def api_admin_delete_movie(movie_id: str):
    ok = store.delete_movie(movie_id)
    if not ok:
        return jsonify({"error": "Movie not found."}), 404
    return jsonify({"message": "Movie and its scheduled shows removed."})


@app.route("/api/admin/theatres", methods=["POST"])
@admin_required
def api_admin_create_theatre():
    payload = request.get_json(silent=True) or {}
    name = str(payload.get("name", "")).strip()
    city = str(payload.get("city", "")).strip()
    if not name or not city:
        return jsonify({"error": "Theatre name and city are required."}), 400
    screens = payload.get("screens") or ["Audi 1", "Audi 2"]
    if isinstance(screens, str):
        screens = [s.strip() for s in screens.split(",") if s.strip()]
    amenities = payload.get("amenities") or ["Dolby Atmos", "M-Ticket"]
    if isinstance(amenities, str):
        amenities = [a.strip() for a in amenities.split(",") if a.strip()]
    theatre = {
        "theatre_id": f"TH-{uuid.uuid4().hex[:6].upper()}",
        "name": name,
        "city": city,
        "area": str(payload.get("area", "Central")).strip(),
        "address": str(payload.get("address", city)).strip(),
        "screens": screens,
        "amenities": amenities,
    }
    store.put_theatre(theatre)
    return jsonify({"message": f"Theatre '{name}' added.", "theatre": theatre}), 201


@app.route("/api/admin/theatres/<theatre_id>", methods=["PUT"])
@admin_required
def api_admin_update_theatre(theatre_id: str):
    theatre = store.get_theatre(theatre_id)
    if not theatre:
        return jsonify({"error": "Theatre not found."}), 404
    payload = request.get_json(silent=True) or {}
    for field in ("name", "city", "area", "address"):
        if field in payload:
            theatre[field] = str(payload[field]).strip()
    if "screens" in payload:
        s = payload["screens"]
        theatre["screens"] = [x.strip() for x in s.split(",") if x.strip()] if isinstance(s, str) else list(s)
    if "amenities" in payload:
        a = payload["amenities"]
        theatre["amenities"] = [x.strip() for x in a.split(",") if x.strip()] if isinstance(a, str) else list(a)
    store.put_theatre(theatre)
    return jsonify({"message": "Theatre updated.", "theatre": theatre})


@app.route("/api/admin/theatres/<theatre_id>", methods=["DELETE"])
@admin_required
def api_admin_delete_theatre(theatre_id: str):
    ok = store.delete_theatre(theatre_id)
    if not ok:
        return jsonify({"error": "Theatre not found."}), 404
    return jsonify({"message": "Theatre deleted."})


@app.route("/api/admin/shows", methods=["GET"])
@admin_required
def api_admin_list_shows():
    movies = {m["movie_id"]: m for m in store.list_movies()}
    theatres = {t["theatre_id"]: t for t in store.list_theatres()}
    enriched = [enrich_show(s, movies, theatres) for s in store.list_shows()]
    enriched.sort(key=lambda x: (x.get("show_date", ""), x.get("show_time", "")))
    return jsonify({"shows": enriched})


@app.route("/api/admin/shows", methods=["POST"])
@admin_required
def api_admin_create_show():
    payload = request.get_json(silent=True) or {}
    movie_id = str(payload.get("movie_id", "")).strip()
    theatre_id = str(payload.get("theatre_id", "")).strip()
    show_date = str(payload.get("show_date", "")).strip()
    show_time = str(payload.get("show_time", "")).strip()
    if not movie_id or not theatre_id or not show_date or not show_time:
        return jsonify({"error": "Movie, theatre, date, and time are required."}), 400
    movie = store.get_movie(movie_id)
    theatre = store.get_theatre(theatre_id)
    if not movie or not theatre:
        return jsonify({"error": "Selected movie or theatre does not exist."}), 404
    show = {
        "show_id": f"SH-{uuid.uuid4().hex[:6].upper()}",
        "movie_id": movie_id,
        "theatre_id": theatre_id,
        "city": theatre["city"],
        "screen_name": str(payload.get("screen_name") or (theatre["screens"][0] if theatre.get("screens") else "Audi 1")).strip(),
        "format": str(payload.get("format") or (movie["formats"][0] if movie.get("formats") else "2D")).strip(),
        "language": str(payload.get("language") or movie.get("language", "English")).strip(),
        "show_date": show_date,
        "show_time": show_time,
        "prices": {
            "regular": max(50, int(payload.get("price_regular") or 200)),
            "premium": max(50, int(payload.get("price_premium") or 300)),
            "recliner": max(50, int(payload.get("price_recliner") or 500)),
        },
        "rows_config": DEFAULT_ROWS_CONFIG,
        "booked_seats": [],
        "seat_version": 1,
        "status": "active",
    }
    store.put_show(show)
    return jsonify({"message": "Showtime scheduled.", "show": compute_show_summary(show)}), 201


@app.route("/api/admin/shows/<show_id>", methods=["DELETE"])
@admin_required
def api_admin_delete_show(show_id: str):
    ok = store.delete_show(show_id)
    if not ok:
        return jsonify({"error": "Show not found."}), 404
    return jsonify({"message": "Show removed."})


@app.route("/api/admin/sns/test", methods=["POST"])
@admin_required
def api_admin_sns_test():
    user = current_user()
    payload = request.get_json(silent=True) or {}
    recipient = str(payload.get("email") or user["email"]).strip().lower()
    if not EMAIL_RE.match(recipient):
        return jsonify({"error": "Enter a valid recipient email."}), 400
    notif = notifier.send(
        event_type="SHOW_REMINDER",
        recipient_email=recipient,
        subject="Movie Magic — SNS Diagnostic Test Notification",
        message=(
            f"Hello!\n\nThis is a diagnostic test notification from Movie Magic ({store.mode.upper()} mode).\n"
            f"Region: {AWS_REGION}\nTopic ARN: {SNS_TOPIC_ARN or 'Simulated Locally'}\n"
            f"Timestamp: {utc_now_iso()}\n\nEverything looks ready for showtime!"
        ),
    )
    return jsonify({"message": f"Test notification processed ({notif['status']}).", "notification": notif})


@app.route("/api/admin/reset-demo", methods=["POST"])
@admin_required
def api_admin_reset_demo():
    if store.mode != "demo":
        return jsonify({"error": "Demo reset is disabled in AWS mode."}), 400
    store.reset_seed()
    return jsonify({"message": "Local demo data restored to default seed state."})


# ---------------------------------------------------------------------------
# Entrypoint
# ---------------------------------------------------------------------------
if __name__ == "__main__":
    host = os.getenv("HOST", "127.0.0.1")
    port = int(os.getenv("PORT", "5000"))
    debug = os.getenv("FLASK_DEBUG", "false").lower() == "true"
    logger.info("Movie Magic running at http://%s:%s (mode=%s)", host, port, store.mode)
    app.run(host=host, port=port, debug=debug)
