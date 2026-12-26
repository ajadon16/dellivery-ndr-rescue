from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

from sqlalchemy.orm import Session

from app.config import Settings
from app.models import IngestCursor
from app.service import upsert_ndr_event
from app.tms_client import TMSClient

logger = logging.getLogger(__name__)


def poll_tms_ndrs(
    db: Session,
    tms_client: TMSClient,
    settings: Settings,
    *,
    status: str = "open",
    max_pages: int = 50,
) -> dict[str, Any]:
    """
    Authoritative paginated poller for GET /v1/ndr?status=open&page=N&per_page=50.
    Compensates for dropped webhooks. Tracks progress in ingest_cursors.
    """
    cursor_key = f"tms_ndr_{status}"
    cursor = db.get(IngestCursor, cursor_key)
    if cursor is None:
        cursor = IngestCursor(source=cursor_key, last_page=0, metadata_json={})
        db.add(cursor)
        db.flush()

    page = 1
    ingested = 0
    updated = 0
    pages_fetched = 0

    while page <= max_pages:
        resp = tms_client.list_ndrs(status=status, page=page, per_page=50)
        if not resp.ok:
            logger.warning("TMS poll failed on page %d: %s %s", page, resp.status_code, resp.error_message)
            return {
                "ok": False,
                "pages_fetched": pages_fetched,
                "ingested": ingested,
                "updated": updated,
                "error": f"HTTP {resp.status_code}: {resp.error_message}",
            }

        data = resp.data or {}
        items = data.get("data") or data.get("items") or data.get("ndrs") or []
        if not isinstance(items, list):
            items = []

        for event in items:
            if not isinstance(event, dict) or not event.get("ndr_id") or not event.get("awb"):
                continue
            _, created = upsert_ndr_event(db, event, settings, source="tms_poll")
            if created:
                ingested += 1
            else:
                updated += 1

        pages_fetched += 1
        cursor.last_page = page
        cursor.last_synced_at = datetime.now(timezone.utc)
        cursor.metadata_json = {"last_ingested": ingested, "last_updated": updated}
        db.commit()

        next_page = data.get("next_page")
        if not next_page or not items:
            break
        page = int(next_page)

    return {
        "ok": True,
        "pages_fetched": pages_fetched,
        "ingested": ingested,
        "updated": updated,
    }
