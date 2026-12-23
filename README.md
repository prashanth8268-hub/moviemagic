# Movie Magic — Smart Movie Ticket Booking System

A full-stack, cloud-native movie ticket booking web application built with **Python Flask**, **Boto3**, **HTML5/CSS3/JavaScript**, **Amazon DynamoDB**, **Amazon SNS**, and **Amazon EC2** secured with an **AWS IAM Role / Instance Profile**.

---

## 1. Project Overview

**Movie Magic** gives moviegoers a fast, responsive, real-time online box office—and provides cinema operators with a full Admin Console to manage movies, theatres, showtimes, bookings, and SNS notifications.

The backend supports **two cleanly separated execution modes**:
- **AWS Cloud Mode** (`APP_MODE=aws`): Uses Amazon DynamoDB (with optimistic concurrency seat locking) and Amazon SNS email notifications via Boto3's default credential chain (EC2 IAM instance profile—zero hardcoded keys).
- **Local Demo Mode** (`APP_MODE=demo` or automatic fallback in `auto` mode): Persists all data in `instance/demo_data.json` with thread-safe atomic writes and simulates SNS email dispatches locally so the complete application works seamlessly offline.

---

## 2. Problem Statement

Traditional movie ticket booking often means long queues, limited visibility into real-time availability, and unclear confirmation of what was booked. During busy weekends and blockbuster releases, moviegoers need a fast, reliable platform to discover shows in their city, select exact seats, and receive instant confirmation—stored securely in **Amazon DynamoDB**, dispatched through **Amazon SNS**, and hosted on **Amazon EC2** secured with an **IAM role**.

---

## 3. Key Features

### Moviegoer Workflows
- **User Registration & Authentication**: Secure password hashing (Werkzeug), HTTP-only sessions, preferred city setting, and automatic SNS email subscription.
- **Discovery & Live Filtering**: Search by movie title, actor, director, or genre; filter by city, genre, language, format (`IMAX 3D`, `4DX`, `Dolby Atmos`, `2D`, `3D`), and sort by rating, popularity, release date, or title.
- **Showtimes by Theatre & Date**: 5-day interactive date strip, theatre amenities badges, and real-time seat availability tags (`Available`, `Filling Fast`, `Almost Full`, `Sold Out`).
- **Interactive Auditorium Seat Map**: Curved glowing screen indicator, rows A–H across `Regular`, `Premium`, and `Recliner` tiers with aisles, live selection chips (max 10 seats), and atomic concurrency locking (prevents double-booking).
- **Pricing & Promo Codes**: Server-side invoice calculation (ticket subtotal + ₹28/seat convenience fee + 18% GST) with live promo validation (`MAGIC50`, `FIRST100`, `WEEKEND15`).
- **Instant Digital E-Ticket**: Printable/PDF-ready ticket stub (`@media print`) with deterministic verification QR SVG, booking reference ID, and SNS email dispatch preview.
- **Booking Management & SNS Inbox**: View confirmed/cancelled tickets, cancel bookings (releases seats + triggers cancellation SNS alert), remove cancelled records, update profile, and read all SNS notifications.

### Cinema Admin Console (`/admin`)
- KPI dashboard (Revenue, Tickets Sold, Confirmed Bookings, Active Shows, Movies Catalog, SNS Notifications).
- Top Movies revenue bar chart.
- Full CRUD for **Movies**, **Theatres**, **Showtimes**, and **Bookings**.
- Live **AWS Infrastructure & DynamoDB** diagnostics panel.
- One-click **Test SNS Notification** button and **Reset Demo Data** button (Demo Mode only).

---

## 4. Technology Stack

| Layer | Technology |
|---|---|
| Backend | Python 3.12, Flask 3, Gunicorn |
| AWS SDK | Boto3 / Botocore (default credential provider chain) |
| Frontend | HTML5, CSS3 (Responsive Dark Obsidian UI), Vanilla JavaScript |
| Database | Amazon DynamoDB (AWS Mode) / Persistent JSON (Local Demo Mode) |
| Notifications | Amazon SNS (Email Topic) / Local Simulated SNS Log |
| Hosting | Amazon EC2 (Linux + systemd + Gunicorn + Nginx) |
| Security | AWS IAM Roles & EC2 Instance Profiles (least-privilege policy) |

---

## 5. Project Folder Structure

```text
movie ticket/
├── app.py                     # Complete single-file Flask backend + DynamoDB/SNS adapters
├── requirements.txt           # Python dependencies
├── .env.example               # Non-secret environment configuration template
├── .gitignore                 # Excludes .venv, .env, __pycache__, etc.
├── README.md                  # Full documentation & AWS deployment guide
├── aws/
│   ├── iam_policy.json        # Least-privilege IAM policy for EC2 instance profile
│   ├── trust_policy.json      # EC2 AssumeRole trust policy
│   └── setup_aws_resources.sh # AWS CLI script to create DynamoDB tables & SNS topic
├── templates/
│   ├── base.html              # Shared layout, navbar, city picker, cloud modal, footer
│   ├── index.html             # Home showcase, live search, filters, offers, coming soon
│   ├── movie_detail.html      # Movie synopsis, cast, date strip, theatre showtimes
│   ├── seat_selection.html    # Interactive auditorium seat map & checkout panel
│   ├── ticket.html            # Printable digital e-ticket stub + QR + SNS preview
│   ├── my_bookings.html       # Ticket history, SNS notification inbox, profile settings
│   ├── auth.html              # Sign In & Create Account with demo quick-fill
│   ├── admin.html             # Cinema Operations Admin Console (full CRUD)
│   └── error.html             # Clean 403/404/500 error page
├── static/
│   ├── css/
│   │   └── style.css          # Responsive cinema-grade styling + print ticket rules
│   ├── js/
│   │   └── script.js          # All interactive frontend workflows & API calls
│   └── images/                # Bespoke vector movie posters & hero cinema artwork
└── instance/
    └── demo_data.json         # Persistent local demo storage (auto-seeded on startup)
```

---

## 6. Application Architecture

```mermaid
flowchart LR
    U["Moviegoer / Admin Browser"] -->|HTTPS| N["Nginx Reverse Proxy"]
    N -->|Proxy :5000| E["Amazon EC2 (Gunicorn + Flask app.py)"]
    E -->|IAM Instance Profile| B["Boto3 SDK (Zero Hardcoded Keys)"]
    B -->|CRUD + Conditional Update| D["Amazon DynamoDB (6 Tables)"]
    B -->|Publish / Subscribe| S["Amazon SNS Topic"]
    S -->|Email| U
```

When running locally without AWS credentials or active tables, `APP_MODE=auto` transparently activates **Local Demo Mode** using `instance/demo_data.json` and local SNS simulation.

---

## 7. DynamoDB Table Design

All tables use `PAY_PER_REQUEST` (on-demand) billing so they scale seamlessly during weekend rushes.

| Table Name (Env Var) | Partition Key | Sort Key / GSI | Purpose |
|---|---|---|---|
| `MovieMagic_Users` (`DYNAMODB_USERS_TABLE`) | `email` (S) | — | Registered moviegoers & admins, PBKDF2 password hashes, city preference, SNS ARN |
| `MovieMagic_Movies` (`DYNAMODB_MOVIES_TABLE`) | `movie_id` (S) | — | Movie catalog, genres, formats, ratings, cast, poster URL, status |
| `MovieMagic_Theatres` (`DYNAMODB_THEATRES_TABLE`) | `theatre_id` (S) | — | Multiplex venues, cities, areas, screens, amenities |
| `MovieMagic_Shows` (`DYNAMODB_SHOWS_TABLE`) | `show_id` (S) | — | Showtimes, tier prices, `booked_seats`, optimistic lock `seat_version` |
| `MovieMagic_Bookings` (`DYNAMODB_BOOKINGS_TABLE`) | `booking_id` (S) | GSI: `UserEmailIndex` (`user_email` PK, `created_at` SK) | Confirmed/cancelled bookings, seat details, invoice totals, SNS status |
| `MovieMagic_Notifications` (`DYNAMODB_NOTIFICATIONS_TABLE`) | `notification_id` (S) | — | Audit log of every booking/cancellation/welcome SNS notification |

To create all tables and the SNS topic automatically using the AWS CLI:
```bash
chmod +x aws/setup_aws_resources.sh
AWS_REGION=ap-south-1 ./aws/setup_aws_resources.sh
```

---

## 8. IAM Role and Permission Requirements

Follow the principle of **least privilege**:
1. Create an IAM Policy named `MovieMagicEC2Policy` using [aws/iam_policy.json](aws/iam_policy.json) (update the region/account ARN if needed).
2. Create an IAM Role named `MovieMagicEC2Role` with the EC2 trust policy in [aws/trust_policy.json](aws/trust_policy.json).
3. Attach `MovieMagicEC2Policy` to `MovieMagicEC2Role`.
4. Attach `MovieMagicEC2Role` to your EC2 instance as its **Instance Profile** (Actions → Security → Modify IAM role).
5. **Never** create or store `AWS_ACCESS_KEY_ID` or `AWS_SECRET_ACCESS_KEY` on the server or in code.

---

## 9. Amazon SNS Topic Configuration

1. Open **Amazon SNS → Topics → Create topic**.
2. Choose **Standard** and name it `MovieMagicBookingNotifications`.
3. Copy the Topic ARN into `SNS_TOPIC_ARN` inside `.env`.
4. Create an **Email** subscription with your email address and confirm the verification link AWS sends to your inbox.
5. Events published by Movie Magic:
   - `USER_REGISTERED` — Welcome email on signup (also requests SNS email subscription).
   - `BOOKING_CONFIRMED` — Full e-ticket receipt, booking ID, seats, and total paid.
   - `BOOKING_CANCELLED` — Cancellation confirmation, released seats, and refund notice.
   - `SHOW_REMINDER` — Admin diagnostic test notification.

---

## 10. Local Installation Instructions

```powershell
# 1. Open workspace
cd "movie ticket"

# 2. Create virtual environment
python -m venv .venv

# 3. Activate virtual environment (Windows PowerShell)
.\.venv\Scripts\Activate.ps1

# 4. Install dependencies
pip install -r requirements.txt
```

---

## 11. Running the Application Locally

```powershell
python app.py
```

Open **http://127.0.0.1:5000** in your browser.

### Pre-Seeded Demo Accounts
| Role | Email | Password |
|---|---|---|
| **Moviegoer** | `aarav@moviemagic.demo` | `User@123` |
| **Cinema Admin** | `admin@moviemagic.demo` | `Admin@123` |

### Promo Codes
- `MAGIC50` — Flat ₹50 off on ticket subtotal ≥ ₹300
- `FIRST100` — Flat ₹100 off on ticket subtotal ≥ ₹500
- `WEEKEND15` — 15% off up to ₹200 on subtotal ≥ ₹250

---

## 12. AWS EC2 Deployment Steps

1. **Launch EC2 Instance**: Amazon Linux 2023 or Ubuntu 22.04 (`t3.small` or `t3.micro`).
2. **Security Group**: Allow inbound TCP `22` (SSH from your IP), `80` (HTTP), and `443` (HTTPS).
3. **Attach IAM Role**: Attach `MovieMagicEC2Role` instance profile (no access keys needed).
4. **Provision AWS Resources**: Run `aws/setup_aws_resources.sh` from a workstation with admin AWS CLI access.
5. **Deploy App on EC2**:
   ```bash
   sudo apt update && sudo apt install -y python3-venv nginx git
   git clone <your-repo-url> /opt/moviemagic
   cd /opt/moviemagic
   python3 -m venv .venv
   source .venv/bin/activate
   pip install -r requirements.txt
   cp .env.example .env
   nano .env   # Set APP_MODE=aws, AWS_REGION, FLASK_SECRET_KEY, and SNS_TOPIC_ARN
   ```
6. **Create systemd service** (`/etc/systemd/system/moviemagic.service`):
   ```ini
   [Unit]
   Description=Movie Magic Flask App (Gunicorn)
   After=network.target

   [Service]
   User=ubuntu
   WorkingDirectory=/opt/moviemagic
   EnvironmentFile=/opt/moviemagic/.env
   ExecStart=/opt/moviemagic/.venv/bin/gunicorn --workers 3 --bind 127.0.0.1:5000 app:app
   Restart=always

   [Install]
   WantedBy=multi-user.target
   ```
   ```bash
   sudo systemctl daemon-reload
   sudo systemctl enable --now moviemagic
   ```
7. **Configure Nginx reverse proxy** (`/etc/nginx/sites-available/moviemagic`):
   ```nginx
   server {
       listen 80;
       server_name _;
       location / {
           proxy_pass http://127.0.0.1:5000;
           proxy_set_header Host $host;
           proxy_set_header X-Real-IP $remote_addr;
           proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
           proxy_set_header X-Forwarded-Proto $scheme;
       }
   }
   ```
   ```bash
   sudo ln -s /etc/nginx/sites-available/moviemagic /etc/nginx/sites-enabled/
   sudo rm -f /etc/nginx/sites-enabled/default
   sudo nginx -t && sudo systemctl restart nginx
   ```

---

## 13. Environment Variable Configuration

Copy `.env.example` to `.env` and configure non-secret settings only:

| Variable | Default | Description |
|---|---|---|
| `APP_MODE` | `auto` | `auto` (use AWS if creds + active tables exist, else demo), `aws`, or `demo` |
| `FLASK_SECRET_KEY` | dev fallback | Random secret string for Flask session cookies |
| `HOST` / `PORT` | `127.0.0.1` / `5000` | Server bind address & port |
| `AWS_REGION` | `ap-south-1` | AWS region hosting DynamoDB & SNS |
| `DYNAMODB_*_TABLE` | `MovieMagic_*` | Table names for Users, Movies, Theatres, Shows, Bookings, Notifications |
| `SNS_TOPIC_ARN` | empty | ARN of your Amazon SNS topic |

---

## 14. Testing Instructions

Run verification against the running local server:
- Confirm `GET /api/health` returns HTTP `200` with `mode: "demo"` (or `"aws"` on EC2).
- Register a new user, verify welcome notification appears in **SNS Notification Inbox**.
- Search/filter movies by city, genre, language, and format.
- Pick a showtime, select seats, apply `MAGIC50`, complete booking, and verify digital e-ticket stub + QR + SNS email preview.
- Refresh the seat map to confirm booked seats are locked (`disabled`).
- Restart the Flask server and confirm the booking persists inside `instance/demo_data.json`.
- Cancel the booking and confirm seats are released and cancellation SNS alert is logged.
- Sign in as `admin@moviemagic.demo`, add/delete a movie or showtime, and run **Send Test SNS Alert**.
