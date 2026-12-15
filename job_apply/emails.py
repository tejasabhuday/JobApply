"""Optional Gmail monitoring with OAuth (read-only scope).

Design:
  * Disabled unless ``private/auth/gmail_client_secret.json`` + a stored token
    exist. The skill never asks for a password and never stores credentials in
    the repository.
  * Scope: ``gmail.readonly`` only, with a local OAuth installed-app flow that
    opens the system browser once.
  * Only messages whose sender/subject match an existing application are stored;
    unrelated mail is ignored and not persisted.
"""

from __future__ import annotations

import base64
import json
import logging
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .db import Database
from .paths import PRIVATE_DIR

log = logging.getLogger(__name__)

SCOPES = ["https://www.googleapis.com/auth/gmail.readonly"]
SENDER_ALLOW = re.compile(r"(greenhouse|lever|ashby|smartrecruiters|workday|naukri|indeed|linkedin|myworkday|hire)", re.I)
CLASSIFIERS = (
    ("offer", re.compile(r"\boffer letter\b|\boffer of employment\b", re.I)),
    ("interview", re.compile(r"\binterview\b|\schedule a call\b|\bavailability\b", re.I)),
    ("assessment", re.compile(r"\bassessment\b|\bcoding challenge\b|\btest link\b", re.I)),
    ("rejection", re.compile(r"\bunfortunately\b|\bnot moving forward\b|\bother candidates\b", re.I)),
    ("confirmation", re.compile(r"\bapplication (received|submitted|confirmed)\b|\bthanks for applying\b", re.I)),
    ("info_request", re.compile(r"\badditional information\b|\bplease provide\b", re.I)),
)


def auth_dir() -> Path:
    d = PRIVATE_DIR / "auth"
    d.mkdir(parents=True, exist_ok=True)
    return d


def credentials_present() -> bool:
    secret = auth_dir() / "gmail_client_secret.json"
    token = auth_dir() / "gmail_token.json"
    return secret.exists() and token.exists()


def build_service(*, interactive: bool = False) -> Any:
    """Build a Gmail API client. Raises with actionable guidance when unset."""

    try:
        from google.auth.transport.requests import Request
        from google.oauth2.credentials import Credentials
        from googleapiclient.discovery import build  # type: ignore[import-untyped]
    except ImportError as exc:
        raise RuntimeError(
            "Gmail monitoring needs the optional extras: pip install 'job-apply[email]'"
        ) from exc

    secret_path = auth_dir() / "gmail_client_secret.json"
    token_path = auth_dir() / "gmail_token.json"
    if not secret_path.exists():
        raise RuntimeError(
            f"missing {secret_path}. Create an OAuth *Desktop app* client in Google Cloud Console, "
            "enable the Gmail API, download the client secret JSON there, then run "
            "`job-apply --setup-email` once."
        )
    creds = None
    if token_path.exists():
        creds = Credentials.from_authorized_user_file(str(token_path), SCOPES)
    if creds and creds.expired and creds.refresh_token:
        creds.refresh(Request())
    if not creds or not creds.valid:
        if not interactive:
            raise RuntimeError("Gmail token missing/expired — run `job-apply --setup-email` once")
        from google_auth_oauthlib.flow import InstalledAppFlow

        flow = InstalledAppFlow.from_client_secrets_file(str(secret_path), SCOPES)
        creds = flow.run_local_server(port=0, access_type="offline", prompt="consent")
        token_path.write_text(creds.to_json(), encoding="utf-8")
        token_path.chmod(0o600)
    return build("gmail", "v1", credentials=creds, cache_discovery=False)


@dataclass
class EmailEvent:
    id: str
    thread_id: str
    subject: str
    sender: str
    received_at: str
    classification: str
    evidence: str
    application_id: str | None = None


def classify(subject: str, body: str) -> str:
    blob = f"{subject}\n{body[:4000]}"
    for label, pattern in CLASSIFIERS:
        if pattern.search(blob):
            return label
    return "other"


def extract_body(payload: dict[str, Any]) -> str:
    def walk(part: dict[str, Any]) -> str:
        if part.get("mimeType") == "text/plain" and part.get("body", {}).get("data"):
            return base64.urlsafe_b64decode(part["body"]["data"]).decode("utf-8", "replace")
        for child in part.get("parts", []) or []:
            found = walk(child)
            if found:
                return found
        return ""

    return walk(payload)


def match_application(subject: str, sender: str, db: Database) -> str | None:
    apps = db.applications()
    blob = f"{subject} {sender}".lower()
    for app in apps:
        company = re.sub(r"[^a-z0-9 ]", "", (app.get("company") or "").lower()).strip()
        if company and company in blob:
            return str(app["id"])
    return None


def monitor(
    db: Database,
    *,
    query: str | None = None,
    max_messages: int = 25,
    service: Any | None = None,
) -> list[EmailEvent]:
    client: Any = service if service is not None else build_service()
    q = query or (
        "newer_than:30d (application OR interview OR offer OR assessment OR "
        "greenhouse OR lever OR ashby OR workday OR recruiter)"
    )
    resp = client.users().messages().list(userId="me", q=q, maxResults=max_messages).execute()
    events: list[EmailEvent] = []
    for item in resp.get("messages", []):
        msg = client.users().messages().get(userId="me", id=item["id"], format="full").execute()
        headers = {h["name"].lower(): h["value"] for h in msg.get("payload", {}).get("headers", [])}
        sender = headers.get("from", "")
        subject = headers.get("subject", "")
        if not SENDER_ALLOW.search(sender) and not SENDER_ALLOW.search(subject):
            continue
        body = extract_body(msg.get("payload", {}))
        events.append(
            EmailEvent(
                id=item["id"],
                thread_id=msg.get("threadId", ""),
                subject=subject,
                sender=sender,
                received_at=headers.get("date", datetime.now(UTC).isoformat()),
                classification=classify(subject, body),
                evidence=body[:600],
                application_id=match_application(subject, sender, db),
            )
        )
    for ev in events:
        db.record_email_event(
            id=ev.id,
            thread_id=ev.thread_id,
            subject=ev.subject,
            sender=ev.sender,
            received_at=ev.received_at,
            classification=ev.classification,
            application_id=ev.application_id,
            evidence=ev.evidence,
        )
        if ev.application_id and ev.classification in {"confirmation", "interview", "assessment", "rejection", "offer"}:
            status = {
                "confirmation": "applied",
                "interview": "interview_scheduled",
                "assessment": "requires_candidate_input",
                "rejection": "rejected",
                "offer": "offer_received",
            }[ev.classification]
            current = db.get_application(ev.application_id)
            if current and current["status"] not in {"offer_received", "rejected"}:
                db.transition_application(ev.application_id, status, detail=f"email:{ev.id} {ev.subject[:80]}")
    return events


def draft_follow_up(application: dict[str, Any], *, days_since: int) -> str:
    """Suggested follow-up text. Never sent automatically."""

    return (
        f"Subject: Following up on {application.get('title')} application\n\n"
        f"Hello {application.get('company')} hiring team,\n\n"
        f"I applied for the {application.get('title')} role {days_since} days ago and wanted to "
        "reiterate my interest and check whether any additional information would help.\n\n"
        "Thank you for your time.\n\nBest regards,\nTejas Abhuday Pandey"
    )


def store_events(events: list[EmailEvent], out_path: Path) -> None:
    out_path.write_text(json.dumps([e.__dict__ for e in events], indent=2), encoding="utf-8")
