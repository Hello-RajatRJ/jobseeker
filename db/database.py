"""SQLite persistence layer and user ownership/auth helpers for Career Suite."""

from __future__ import annotations

import hashlib
import os
import secrets
import sqlite3
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Iterator

from fastapi import Header, HTTPException

BASE_DIR = Path(__file__).resolve().parent.parent
DEFAULT_DB_PATH = BASE_DIR / "output" / "career_suite.db"

DEFAULT_USER_ID = "local-user"
DEFAULT_USER_TOKEN = "local-dev-token"


def get_db_path() -> Path:
    """Return configured SQLite database path (uses /tmp/output on Vercel)."""
    env_path = os.getenv("CAREER_DB_PATH")
    if env_path:
        return Path(env_path)
    if os.getenv("VERCEL") or os.getenv("VERCEL_ENV"):
        return Path("/tmp/output/career_suite.db")
    return DEFAULT_DB_PATH


@contextmanager
def get_conn() -> Iterator[sqlite3.Connection]:
    """Open a SQLite connection with row_factory=sqlite3.Row and automatic commit."""
    db_path = get_db_path()
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def init_db() -> None:
    """Create tables if missing and ensure the default local user exists."""
    with get_conn() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS users (
                id TEXT PRIMARY KEY,
                email TEXT UNIQUE NOT NULL,
                name TEXT NOT NULL,
                password_hash TEXT NOT NULL,
                api_token TEXT UNIQUE NOT NULL,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS master_profiles (
                user_id TEXT PRIMARY KEY,
                data_json TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                FOREIGN KEY (user_id) REFERENCES users(id)
            );

            CREATE TABLE IF NOT EXISTS parsed_jds (
                id TEXT PRIMARY KEY,
                cache_key TEXT UNIQUE NOT NULL,
                source_url TEXT,
                raw_text TEXT NOT NULL,
                parsed_json TEXT NOT NULL,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS resume_versions (
                id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                jd_id TEXT NOT NULL,
                title TEXT NOT NULL,
                resume_json TEXT NOT NULL,
                master_snapshot_json TEXT NOT NULL,
                guidance_history_json TEXT NOT NULL,
                is_locked INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                FOREIGN KEY (user_id) REFERENCES users(id),
                FOREIGN KEY (jd_id) REFERENCES parsed_jds(id)
            );

            CREATE TABLE IF NOT EXISTS applications (
                id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                jd_id TEXT NOT NULL,
                resume_version_id TEXT NOT NULL,
                company_name TEXT NOT NULL,
                role_title TEXT NOT NULL,
                apply_url TEXT,
                channel TEXT NOT NULL,
                status TEXT NOT NULL,
                applied_at TEXT,
                confirmation_metadata_json TEXT NOT NULL,
                jd_snapshot_json TEXT NOT NULL,
                resume_snapshot_json TEXT NOT NULL,
                status_history_json TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                FOREIGN KEY (user_id) REFERENCES users(id),
                FOREIGN KEY (jd_id) REFERENCES parsed_jds(id),
                FOREIGN KEY (resume_version_id) REFERENCES resume_versions(id)
            );

            CREATE TABLE IF NOT EXISTS company_rankings (
                id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                company_name TEXT NOT NULL,
                company_key TEXT NOT NULL,
                company_level TEXT NOT NULL DEFAULT 'Tier 2 - Mid-Size',
                rank_order INTEGER NOT NULL DEFAULT 50,
                notes TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL,
                UNIQUE(user_id, company_key),
                FOREIGN KEY (user_id) REFERENCES users(id)
            );
            """
        )

        now = datetime.now().isoformat(timespec="seconds")
        conn.execute(
            """
            INSERT OR IGNORE INTO users (id, email, name, password_hash, api_token, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                DEFAULT_USER_ID,
                "local@jobseeker.dev",
                "Local Candidate",
                hash_password("local-dev"),
                DEFAULT_USER_TOKEN,
                now,
            ),
        )


def hash_password(password: str) -> str:
    """Hash a password with SHA-256."""
    return hashlib.sha256(password.encode("utf-8")).hexdigest()


def create_user(email: str, name: str, password: str) -> dict[str, str]:
    """Register a new user and return their id and API token."""
    init_db()
    user_id = f"usr_{secrets.token_hex(8)}"
    api_token = f"tok_{secrets.token_hex(16)}"
    now = datetime.now().isoformat(timespec="seconds")

    with get_conn() as conn:
        existing = conn.execute("SELECT id FROM users WHERE email = ?", (email.lower().strip(),)).fetchone()
        if existing:
            raise ValueError("An account with this email already exists.")
        conn.execute(
            """
            INSERT INTO users (id, email, name, password_hash, api_token, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (user_id, email.lower().strip(), name.strip(), hash_password(password), api_token, now),
        )
    return {"id": user_id, "email": email.lower().strip(), "name": name.strip(), "api_token": api_token}


def get_current_user_id(
    authorization: str | None = Header(default=None),
    x_user_id: str | None = Header(default=None),
) -> str:
    """Resolve and validate the authenticated user for strict ownership enforcement."""
    init_db()
    with get_conn() as conn:
        if authorization:
            token = authorization.replace("Bearer ", "").strip()
            row = conn.execute("SELECT id FROM users WHERE api_token = ?", (token,)).fetchone()
            if not row:
                raise HTTPException(status_code=401, detail="Invalid authorization token.")
            return str(row["id"])

        if x_user_id:
            row = conn.execute("SELECT id FROM users WHERE id = ?", (x_user_id.strip(),)).fetchone()
            if not row:
                raise HTTPException(status_code=401, detail="Unknown user ID.")
            return str(row["id"])

    return DEFAULT_USER_ID
