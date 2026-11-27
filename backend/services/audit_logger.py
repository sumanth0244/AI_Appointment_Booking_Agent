"""Immutable, append-only audit log."""
import json
from datetime import datetime

from models.database import AuditAction, AuditLog, async_session


class AuditLogger:
    def __init__(self, clinic_id: str, session_id: str):
        self.clinic_id = clinic_id
        self.session_id = session_id

    async def log(self, action: AuditAction, details: dict = None):
        entry = AuditLog(
            clinic_id=self.clinic_id,
            session_id=self.session_id,
            action=action,
            details=details or {},
            timestamp=datetime.now(),
        )
        async with async_session() as session:
            session.add(entry)
            await session.commit()
        print(f"[AUDIT] {self.clinic_id}/{self.session_id}: "
              f"{action.value} - {json.dumps(details or {}, default=str)}")
