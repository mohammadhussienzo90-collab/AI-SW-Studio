"""Cross-platform setup and loopback-only launcher for AI Software Studio."""

from __future__ import annotations

import argparse
import os
import secrets
import subprocess
import sys
import venv
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parent
VENV_DIR = PROJECT_ROOT / ".venv"
ENV_FILE = PROJECT_ROOT / ".env"
REQUIREMENTS_FILE = PROJECT_ROOT / "requirements.txt"


def _venv_python() -> Path:
    if os.name == "nt":
        return VENV_DIR / "Scripts" / "python.exe"
    return VENV_DIR / "bin" / "python"


def _run(command: list[str]) -> None:
    print("+", " ".join(command), flush=True)
    subprocess.run(command, cwd=PROJECT_ROOT, check=True)


def _create_local_secret() -> None:
    try:
        with ENV_FILE.open("x", encoding="utf-8") as env_file:
            env_file.write(f"DJANGO_SECRET_KEY={secrets.token_urlsafe(50)}\n")
    except FileExistsError:
        return
    if os.name != "nt":
        ENV_FILE.chmod(0o600)
    print("Created a private local .env file.", flush=True)


def setup() -> None:
    if sys.version_info[:2] != (3, 14):
        raise SystemExit("Python 3.14.x is required. Run this script with Python 3.14.")
    if not REQUIREMENTS_FILE.is_file():
        raise SystemExit(f"Missing dependency file: {REQUIREMENTS_FILE}")

    python = _venv_python()
    if VENV_DIR.exists() and not python.is_file():
        raise SystemExit(f"The existing virtual environment is incomplete: {VENV_DIR}")
    if not VENV_DIR.exists():
        venv.EnvBuilder(with_pip=True).create(VENV_DIR)

    _run([str(python), "-m", "pip", "install", "-r", str(REQUIREMENTS_FILE)])
    _create_local_secret()
    _run([str(python), "manage.py", "migrate", "--noinput"])
    print("Setup complete. Create an admin account, then run: python bootstrap.py run")


def run() -> None:
    python = _venv_python()
    if not python.is_file() or not ENV_FILE.is_file():
        raise SystemExit("Run `python bootstrap.py setup` before starting the app.")
    _run([str(python), "manage.py", "runserver", "127.0.0.1:8000"])


def main() -> None:
    parser = argparse.ArgumentParser(description="Set up or run AI Software Studio locally.")
    parser.add_argument("command", choices=("setup", "run"))
    args = parser.parse_args()
    if args.command == "setup":
        setup()
    else:
        run()


if __name__ == "__main__":
    main()
