"""The public demo (DEMO=true): a deployment anyone can open without an account.

- Uploads and deletes are off; the eight sample documents are indexed at startup with the
  access evaluation's departments (pay is HR's, the security policy and incident runbook
  are the security team's).
- A visitor picks one of three demo users (the `X-Demo-User` header). That user's
  department then goes through the same Postgres row-level security as a real sign-in.
  This is a demo sign-in: anyone can pick any user. Real deployments use AUTH=supabase.
- Each visitor has the per-minute limit from RATE_LIMIT_PER_MINUTE, and all visitors share
  a daily cap on questions, since every question can cost an LLM call. The cap lives in
  this process's memory, so a restart (the app sleeps when nobody uses it) resets it.
"""

import datetime as dt
from collections.abc import Callable
from pathlib import Path

from sqlalchemy import func, select

from app.auth import Caller

USERS = {
    "hr": ("HR", Caller(department="hr")),
    "security": ("Security", Caller(department="security")),
    "staff": ("Other staff (no department)", Caller()),
}
DEFAULT_USER = "staff"
# File name without extension -> department; everything else is for everyone.
DEPARTMENTS = {
    "compensation_and_benefits": "hr",
    "security_policy": "security",
    "incident_response_runbook": "security",
}


def caller_for(user: str | None) -> Caller:
    """The demo user a visitor picked; unknown or missing names get the default user."""
    return USERS.get(user or DEFAULT_USER, USERS[DEFAULT_USER])[1]


def _utc_today() -> dt.date:
    return dt.datetime.now(dt.UTC).date()


class DailyCap:
    """At most `limit` questions per UTC day, for all visitors together."""

    def __init__(self, limit: int, today: Callable[[], dt.date] = _utc_today) -> None:
        self.limit, self.today = limit, today
        self.day, self.used = today(), 0

    def _roll(self) -> None:
        if self.today() != self.day:
            self.day, self.used = self.today(), 0

    def take(self, cost: int = 1) -> bool:
        """cost: how many LLM calls the question may need at most."""
        self._roll()
        if self.used + cost > self.limit:
            return False
        self.used += cost
        return True

    def left(self) -> int:
        self._roll()
        return max(0, self.limit - self.used)


async def seed(documents_dir: Path) -> int:
    """Index the sample documents unless the database already has documents.
    Returns how many were indexed."""
    from app.db import Document, SessionLocal
    from app.ingest import index_document

    async with SessionLocal() as db:
        if await db.scalar(select(func.count(Document.id))):
            return 0
        count = 0
        for path in sorted(documents_dir.iterdir()):
            file_type = path.suffix.lstrip(".").lower()
            if not path.is_file() or file_type not in ("md", "txt", "pdf", "docx"):
                continue
            department = DEPARTMENTS.get(path.stem)
            await index_document(db, path.name, file_type, path.read_bytes(), department)
            count += 1
    return count
