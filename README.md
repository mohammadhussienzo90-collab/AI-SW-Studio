# AI Software Studio

A local-first, offline-capable Django engineering workstation for independent software engineers built to answer:

> *"Which requirement did we agree on, and do these test results still apply to the code in front of me?"*

## Implemented Features (V0.1 + Gate G1 + Gate G2)

- **Dashboard (`/`)**: Live status counts, due/overdue reminders, search across title & brief, status/tag filters, sorting, reorderable & collapsible sections persisted in `localStorage`, quick-start templates, and recent activity.
- **Requirements & Immutable Revisions**: Create project-scoped requirements, draft immutable revisions, accept revisions as founder with atomic `expected_version` checks and HTTP `409 Conflict` draft retention.
- **Architecture Decisions (ADRs)**: Record ADRs linked to revisions and supersede active ADRs with version-conflict protection.
- **Task Workflow & Dependencies**: `Task.workflow_state` single source of truth (`draft` → `ready` → `in_progress` → `in_review` → `accepted`/`rework`/`blocked`) with dependency blocking.
- **Manual Editor Handoff Packet**: Read-only preview (`/projects/<id>/tasks/<task_id>/packet/`) with runtime `SECRET_KEY` + pattern redaction and sensitive-path omission (no auto-execution).
- **Evidence Freshness & Persistent Test Bar**: Mandatory `VerificationCase`s, SHA-256 `CandidateManifest`s (UI or `record_candidate` CLI), symlink/traversal guards, explicit text states (`PASSED`, `FAILED`, `STALE`, `RUNNING`, `UNVERIFIED`, `NEVER RUN`), and founder-only acceptance with **zero override** on stale/missing/failing mandatory cases.
- **Offline Export & Security**: Project-scoped JSON export (`/projects/<id>/export/`), CSRF protection, least-privilege permissions, and automatic login enforcement when `DEBUG=False` (`projects.E001` deploy check).

## Tech Stack

- Python `3.14.x` (isolated `.venv`)
- Django `6.0.11` + `python-dotenv 1.2.5`
- SQLite (local-first default)
- Vanilla CSS and JavaScript (zero CDN dependencies)
- Production: Gunicorn, PostgreSQL, WhiteNoise, Docker Compose, and Caddy-managed HTTPS

## Download and Run (Windows, macOS, Linux)

1. Install Python **3.14.x** from <https://www.python.org/downloads/> (3.14.4 is tested; on Windows, enable the Python launcher). Download the ZIP from [GitHub Releases](https://github.com/mohammadhussienzo90-collab/AI-SW-Studio/releases/latest) and extract it, or clone the repository.
2. From the extracted project folder, run the setup command for your platform. It creates an isolated `.venv`, installs pinned dependencies, generates a fresh local `.env` secret without overwriting an existing one, and applies database migrations.

   **Windows PowerShell**
   ```powershell
   py -3.14 bootstrap.py setup
   ```

   **macOS / Linux**
   ```sh
   python3.14 bootstrap.py setup
   ```

3. Create the local founder/admin account:

   **Windows PowerShell**
   ```powershell
   .\.venv\Scripts\python.exe manage.py createsuperuser
   ```

   **macOS / Linux**
   ```sh
   .venv/bin/python manage.py createsuperuser
   ```

4. Start the app on the local computer:

   **Windows PowerShell**
   ```powershell
   .\.venv\Scripts\python.exe bootstrap.py run
   ```

   **macOS / Linux**
   ```sh
   .venv/bin/python bootstrap.py run
   ```

   Open <http://127.0.0.1:8000/> and sign in. Press `Ctrl+C` in the terminal to stop the server.

The setup can also be run manually using a Python 3.14 virtual environment and `pip install -r requirements.txt`. The database and generated secret stay in the extracted project folder and are excluded from Git. Back up `db.sqlite3` yourself if you need to preserve your local work.

### Safe-use notes

- This is a local development workstation, not a production web server. The launcher binds only to `127.0.0.1`; do not change it to `0.0.0.0` or expose it to the Internet.
- Keep `.env` and `db.sqlite3` private. Do not upload them to issue trackers, public repositories, or shared archives. Setup never replaces an existing `.env`.
- Use a separate, trusted folder for project files opened by the app. Only run software you trust; the controlled runner is not a general-purpose sandbox.
- The local launcher uses Django's development server and `DEBUG=True`. Do not expose that launcher to the Internet; use the production setup below for a cloud host.

## Deploy to a Linux VPS

The production setup runs the app behind Caddy, with PostgreSQL storage. Docker Engine and the Docker Compose plugin are required on the VPS; expose inbound TCP ports 80 and 443, and point the app's DNS record to the server before starting Caddy. The app container itself is not published to the host.

1. Clone the repository on the VPS and copy `.env.production.example` to `.env.production`.
2. Set `DOMAIN`, `DJANGO_ALLOWED_HOSTS`, and `DJANGO_CSRF_TRUSTED_ORIGINS` to the real hostname (the trusted origin must include `https://`). Generate and set unique long random values for `DJANGO_SECRET_KEY` and `POSTGRES_PASSWORD`. Keep `.env.production` private and outside backups shared publicly.
3. Start the stack from the repository directory:

   ```sh
   docker compose --env-file .env.production up -d --build
   ```

   The web container waits for PostgreSQL, applies migrations, collects static files, and starts Gunicorn. Caddy obtains and renews the HTTPS certificate when DNS and ports are correct.
4. Create the first account and inspect startup logs:

   ```sh
   docker compose --env-file .env.production exec web python manage.py createsuperuser
   docker compose --env-file .env.production logs -f web caddy
   ```

5. Back up PostgreSQL regularly, and before upgrades:

   ```sh
   docker compose --env-file .env.production exec -T db \
     sh -c 'pg_dump -U "$POSTGRES_USER" "$POSTGRES_DB"' > ai-sw-studio.sql
   ```

   The named `postgres_data` volume persists across container replacements. `docker compose down -v` deletes that database volume; do not use it unless you intend to erase the database.

For an update, fetch the chosen revision, rebuild and start the stack with the same `docker compose --env-file .env.production up -d --build` command, then verify the app and logs. Back up first; a database restore is the recovery path if an application migration is not backward-compatible. Keep OS, Docker, and image updates on a regular maintenance schedule.

HSTS is enabled for one year in production. HSTS subdomains and preload are intentionally disabled by default; enable them only after confirming every subdomain is HTTPS-only and the domain meets browser preload requirements.

### Automation choices

- **Included:** GitHub Actions runs the test suite on Linux, macOS, and Windows, checks the production Django configuration, and builds the deployment image on pushes and pull requests.
- **Recommended rollout:** deploy manually to the VPS after CI passes; this avoids storing server credentials in GitHub before the host, DNS, and rollback procedure are established.
- **Later option:** add a protected GitHub Environment and a manual, approval-gated deploy workflow once you choose an image registry and configure narrowly scoped SSH/deploy credentials. Avoid auto-deploying every branch directly to production.

This deployment gives the application a production WSGI server and a persistent relational database. Before treating it as high-availability or compliance-ready, add off-host encrypted backups with restore drills, monitoring/alerts, and a documented recovery objective. The current app is a single-instance workstation and does not include horizontal scaling or automated backup infrastructure.

## CLI Candidate Manifest Hashing

Record a read-only SHA-256 manifest from your terminal:

```powershell
.\.venv\Scripts\python.exe manage.py record_candidate --project-id 1 --candidate-id cand-001 --actor <username>
```

## Verification

```powershell
.\.venv\Scripts\python.exe -m compileall -q config projects manage.py
.\.venv\Scripts\python.exe -u manage.py check
.\.venv\Scripts\python.exe -u manage.py makemigrations --check --dry-run
.\.venv\Scripts\python.exe manage.py test projects -v 2
```
