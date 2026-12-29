# AI Software Studio

A local-first, offline-capable Django `6.0.3` engineering workstation for independent software engineers built to answer:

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

- Python `3.14.4` (isolated `.venv`)
- Django `6.0.3` + `python-dotenv 1.2.1`
- SQLite (local-first default)
- Vanilla CSS and JavaScript (zero CDN dependencies)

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
- The app uses Django's development server and `DEBUG=True`. Do not deploy this configuration for public or multi-user access.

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

See [AGENTS.md](AGENTS.md), [ARCHITECTURE.md](ARCHITECTURE.md), and [CHANGELOG.md](CHANGELOG.md) for architecture invariants and change history.
