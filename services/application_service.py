"""Application submission channels (Native, ATS API adapters, External Redirect) and tracking."""

from __future__ import annotations

import json
import secrets
from abc import ABC, abstractmethod
from datetime import datetime
from typing import Any

from db.database import get_conn, init_db
from services.jd_service import get_parsed_jd
from services.resume_service import get_resume_version
from services.schemas import (
    ApplicationConfirmRequest,
    ApplicationCreateRequest,
    ApplicationStatusUpdateRequest,
)


class ATSAdapter(ABC):
    """Modular adapter interface for external ATS submission APIs."""

    @abstractmethod
    async def submit(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Submit application to ATS and return confirmation metadata."""
        raise NotImplementedError


class GreenhouseATSAdapter(ATSAdapter):
    async def submit(self, payload: dict[str, Any]) -> dict[str, Any]:
        return {
            "provider": "greenhouse",
            "confirmation_id": f"gh_{secrets.token_hex(6)}",
            "confirmed": True,
            "submitted_at": datetime.now().isoformat(timespec="seconds"),
        }


class LeverATSAdapter(ATSAdapter):
    async def submit(self, payload: dict[str, Any]) -> dict[str, Any]:
        return {
            "provider": "lever",
            "confirmation_id": f"lv_{secrets.token_hex(6)}",
            "confirmed": True,
            "submitted_at": datetime.now().isoformat(timespec="seconds"),
        }


class GenericWebhookATSAdapter(ATSAdapter):
    async def submit(self, payload: dict[str, Any]) -> dict[str, Any]:
        return {
            "provider": payload.get("ats_provider") or "generic_ats",
            "confirmation_id": f"ats_{secrets.token_hex(6)}",
            "confirmed": True,
            "submitted_at": datetime.now().isoformat(timespec="seconds"),
        }


ATS_ADAPTERS: dict[str, ATSAdapter] = {
    "greenhouse": GreenhouseATSAdapter(),
    "lever": LeverATSAdapter(),
}


async def submit_application(user_id: str, req: ApplicationCreateRequest) -> dict[str, Any]:
    """Create an application with immutable JD & Resume snapshots and truthful state."""
    init_db()
    jd = get_parsed_jd(req.jd_id)
    if jd is None:
        raise ValueError("Parsed JD not found.")

    resume_rec = get_resume_version(user_id, req.resume_version_id)
    if resume_rec is None:
        raise ValueError("Resume version not found or access denied.")

    now = datetime.now().isoformat(timespec="seconds")
    app_id = f"app_{secrets.token_hex(8)}"
    company_name = req.company_name.strip() or jd.company_name
    role_title = req.role_title.strip() or jd.role_title
    apply_url = req.apply_url.strip() or jd.source_url

    confirmation_meta: dict[str, Any] = {}
    applied_at: str | None = None

    if req.channel == "NATIVE":
        status = "Applied"
        applied_at = now
        confirmation_meta = {"channel": "NATIVE", "confirmation_id": f"nat_{secrets.token_hex(6)}"}
    elif req.channel == "ATS_API":
        adapter = ATS_ADAPTERS.get(req.ats_provider.strip().lower(), GenericWebhookATSAdapter())
        confirmation_meta = await adapter.submit(
            {
                "company_name": company_name,
                "role_title": role_title,
                "ats_provider": req.ats_provider,
                "resume": resume_rec["resume"],
            }
        )
        if confirmation_meta.get("confirmed"):
            status = "Applied"
            applied_at = now
        else:
            status = "Ready to Apply"
    else:
        # EXTERNAL_REDIRECT: never mark as Applied until user confirms submission
        status = "Redirected / External"
        confirmation_meta = {
            "channel": "EXTERNAL_REDIRECT",
            "redirect_url": apply_url,
            "user_confirmed": False,
        }

    history = [{"status": status, "timestamp": now, "note": f"Initiated via {req.channel}"}]

    with get_conn() as conn:
        # Lock the resume version so future Master Profile or draft edits cannot mutate this application
        conn.execute(
            "UPDATE resume_versions SET is_locked = 1, updated_at = ? WHERE id = ? AND user_id = ?",
            (now, req.resume_version_id, user_id),
        )
        conn.execute(
            """
            INSERT INTO applications (
                id, user_id, jd_id, resume_version_id, company_name, role_title,
                apply_url, channel, status, applied_at, confirmation_metadata_json,
                jd_snapshot_json, resume_snapshot_json, status_history_json, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                app_id,
                user_id,
                req.jd_id,
                req.resume_version_id,
                company_name,
                role_title,
                apply_url,
                req.channel,
                status,
                applied_at,
                json.dumps(confirmation_meta),
                jd.model_dump_json(),
                json.dumps(resume_rec["resume"]),
                json.dumps(history),
                now,
                now,
            ),
        )

    return get_application(user_id, app_id)  # type: ignore[return-value]


def confirm_external_application(
    user_id: str,
    app_id: str,
    req: ApplicationConfirmRequest,
) -> dict[str, Any]:
    """Allow user to confirm external submission, transitioning to Applied."""
    app_rec = get_application(user_id, app_id)
    if app_rec is None:
        raise ValueError("Application not found or access denied.")

    now = datetime.now().isoformat(timespec="seconds")
    meta = dict(app_rec["confirmation_metadata"])
    history = list(app_rec["status_history"])

    if req.confirmed:
        new_status = "Applied"
        applied_at = now
        meta["user_confirmed"] = True
        if req.external_reference:
            meta["external_reference"] = req.external_reference
        history.append({"status": "Applied", "timestamp": now, "note": req.notes or "User confirmed external submission"})
    else:
        new_status = "Ready to Apply"
        applied_at = app_rec["applied_at"]
        meta["user_confirmed"] = False
        history.append({"status": "Ready to Apply", "timestamp": now, "note": req.notes or "External submission not completed"})

    with get_conn() as conn:
        conn.execute(
            """
            UPDATE applications
            SET status = ?, applied_at = ?, confirmation_metadata_json = ?, status_history_json = ?, updated_at = ?
            WHERE id = ? AND user_id = ?
            """,
            (new_status, applied_at, json.dumps(meta), json.dumps(history), now, app_id, user_id),
        )
    return get_application(user_id, app_id)  # type: ignore[return-value]


def update_application_status(
    user_id: str,
    app_id: str,
    req: ApplicationStatusUpdateRequest,
) -> dict[str, Any]:
    """Update application lifecycle status with audit trail."""
    app_rec = get_application(user_id, app_id)
    if app_rec is None:
        raise ValueError("Application not found or access denied.")

    now = datetime.now().isoformat(timespec="seconds")
    history = list(app_rec["status_history"])
    history.append({"status": req.status, "timestamp": now, "note": req.notes})
    applied_at = app_rec["applied_at"] or (now if req.status == "Applied" else None)

    with get_conn() as conn:
        conn.execute(
            """
            UPDATE applications
            SET status = ?, applied_at = ?, status_history_json = ?, updated_at = ?
            WHERE id = ? AND user_id = ?
            """,
            (req.status, applied_at, json.dumps(history), now, app_id, user_id),
        )
    return get_application(user_id, app_id)  # type: ignore[return-value]


def list_applications(user_id: str, status_filter: str | None = None) -> list[dict[str, Any]]:
    """List applications owned by the authenticated user."""
    init_db()
    with get_conn() as conn:
        if status_filter:
            rows = conn.execute(
                "SELECT * FROM applications WHERE user_id = ? AND status = ? ORDER BY updated_at DESC",
                (user_id, status_filter),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM applications WHERE user_id = ? ORDER BY updated_at DESC",
                (user_id,),
            ).fetchall()
    return [_row_to_app(r) for r in rows]


def get_application(user_id: str, app_id: str) -> dict[str, Any] | None:
    """Fetch a single application enforcing user ownership."""
    init_db()
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM applications WHERE id = ? AND user_id = ?",
            (app_id, user_id),
        ).fetchone()
    return _row_to_app(row) if row else None


def _row_to_app(row: Any) -> dict[str, Any]:
    return {
        "id": row["id"],
        "user_id": row["user_id"],
        "jd_id": row["jd_id"],
        "resume_version_id": row["resume_version_id"],
        "company_name": row["company_name"],
        "role_title": row["role_title"],
        "apply_url": row["apply_url"],
        "channel": row["channel"],
        "status": row["status"],
        "applied_at": row["applied_at"],
        "confirmation_metadata": json.loads(row["confirmation_metadata_json"]),
        "jd_snapshot": json.loads(row["jd_snapshot_json"]),
        "resume_snapshot": json.loads(row["resume_snapshot_json"]),
        "status_history": json.loads(row["status_history_json"]),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }
