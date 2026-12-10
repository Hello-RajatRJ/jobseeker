"""Company ranking and level/tier management service."""

from __future__ import annotations

import re
import secrets
from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field

from db.database import get_conn, init_db

COMPANY_LEVELS: tuple[str, ...] = (
    "Dream Company",
    "Tier 1 - Enterprise / MNC",
    "Tier 2 - Mid-Size / Product",
    "Tier 3 - Startup / Agency",
    "Watchlist / Low Priority",
)

DEFAULT_MOHALI_RANKINGS: list[tuple[str, str, int, str]] = [
    ("Net Solutions", "Tier 1 - Enterprise / MNC", 1, "Phase 8B flagship digital engineering"),
    ("SmartData Enterprises", "Tier 2 - Mid-Size / Product", 2, "Sector 82 IT City healthcare & AI"),
    ("Bebo Technologies", "Tier 2 - Mid-Size / Product", 3, "Quark City QA & engineering"),
    ("Signity Solutions", "Tier 2 - Mid-Size / Product", 4, "Phase 8B web, mobile & automation"),
    ("Seasia Infotech", "Tier 2 - Mid-Size / Product", 5, "Phase 8B enterprise IT"),
    ("Zapbuild", "Tier 3 - Startup / Agency", 6, "Phase 8B web & mobile"),
]


class CompanyRankingRequest(BaseModel):
    company_name: str
    company_level: str = "Tier 2 - Mid-Size / Product"
    rank_order: int = Field(default=10, ge=1, le=9999)
    notes: str = ""


def normalize_company_key(name: str) -> str:
    """Normalize company name for matching across Career Pages and 3rd-party boards."""
    cleaned = re.sub(
        r"\b(pvt|ltd|private|limited|inc|llc|llp|india|corp|corporation)\b",
        "",
        (name or "").lower(),
    )
    return re.sub(r"[^a-z0-9]+", "", cleaned)


def _seed_defaults_if_empty(user_id: str) -> None:
    with get_conn() as conn:
        count_row = conn.execute(
            "SELECT COUNT(*) AS cnt FROM company_rankings WHERE user_id = ?",
            (user_id,),
        ).fetchone()
        if count_row and int(count_row["cnt"]) > 0:
            return

        now = datetime.now().isoformat(timespec="seconds")
        for comp_name, level, rank_ord, notes in DEFAULT_MOHALI_RANKINGS:
            conn.execute(
                """
                INSERT OR IGNORE INTO company_rankings (
                    id, user_id, company_name, company_key, company_level, rank_order, notes, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    f"cr_{secrets.token_hex(6)}",
                    user_id,
                    comp_name,
                    normalize_company_key(comp_name),
                    level,
                    rank_ord,
                    notes,
                    now,
                ),
            )


def list_company_rankings(user_id: str) -> list[dict[str, Any]]:
    """Return all company rankings sorted by rank_order ASC."""
    init_db()
    _seed_defaults_if_empty(user_id)
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT id, user_id, company_name, company_key, company_level, rank_order, notes, updated_at
            FROM company_rankings
            WHERE user_id = ?
            ORDER BY rank_order ASC, company_name ASC
            """,
            (user_id,),
        ).fetchall()
    return [dict(r) for r in rows]


def get_rankings_lookup(user_id: str) -> dict[str, dict[str, Any]]:
    """Return {company_key: ranking_dict} for fast job enrichment."""
    return {r["company_key"]: r for r in list_company_rankings(user_id)}


def upsert_company_ranking(user_id: str, req: CompanyRankingRequest) -> dict[str, Any]:
    """Create or update a company's ranking and level."""
    init_db()
    _seed_defaults_if_empty(user_id)
    name = " ".join(req.company_name.split()).strip()
    if not name:
        raise ValueError("company_name cannot be empty.")

    key = normalize_company_key(name)
    now = datetime.now().isoformat(timespec="seconds")

    with get_conn() as conn:
        existing = conn.execute(
            "SELECT id FROM company_rankings WHERE user_id = ? AND company_key = ?",
            (user_id, key),
        ).fetchone()
        if existing:
            ranking_id = str(existing["id"])
            conn.execute(
                """
                UPDATE company_rankings
                SET company_name = ?, company_level = ?, rank_order = ?, notes = ?, updated_at = ?
                WHERE id = ? AND user_id = ?
                """,
                (name, req.company_level.strip(), req.rank_order, req.notes.strip(), now, ranking_id, user_id),
            )
        else:
            ranking_id = f"cr_{secrets.token_hex(6)}"
            conn.execute(
                """
                INSERT INTO company_rankings (
                    id, user_id, company_name, company_key, company_level, rank_order, notes, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    ranking_id,
                    user_id,
                    name,
                    key,
                    req.company_level.strip(),
                    req.rank_order,
                    req.notes.strip(),
                    now,
                ),
            )

        row = conn.execute(
            "SELECT * FROM company_rankings WHERE id = ? AND user_id = ?",
            (ranking_id, user_id),
        ).fetchone()
    return dict(row)


def delete_company_ranking(user_id: str, ranking_id: str) -> bool:
    """Delete a company ranking entry owned by the authenticated user."""
    init_db()
    with get_conn() as conn:
        cur = conn.execute(
            "DELETE FROM company_rankings WHERE id = ? AND user_id = ?",
            (ranking_id, user_id),
        )
    return cur.rowcount > 0
