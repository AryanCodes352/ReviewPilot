import json
from datetime import timedelta

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert

from reviewpilot.events import parse_delivery
from reviewpilot.storage import deliveries, webhook_retries

RECOVERABLE_EVENTS = {"pull_request", "issue_comment", "pull_request_review_comment"}


def _reserve(engine, guid):
    now = sa.func.statement_timestamp()
    reserve = insert(webhook_retries).values(
        delivery_id=guid, attempts=1, reserved_until=now + timedelta(minutes=20)
    )
    with engine.begin() as connection:
        if connection.scalar(
            sa.select(deliveries.c.delivery_id).where(deliveries.c.delivery_id == guid)
        ):
            return False
        return bool(
            connection.scalar(
                reserve.on_conflict_do_update(
                    index_elements=[webhook_retries.c.delivery_id],
                    set_={
                        "attempts": webhook_retries.c.attempts + 1,
                        "reserved_until": reserve.excluded.reserved_until,
                    },
                    where=(webhook_retries.c.attempts < 3)
                    & (webhook_retries.c.reserved_until <= now),
                ).returning(webhook_retries.c.delivery_id)
            )
        )


def recover_deliveries(app, engine, repository, number):
    """Redeliver bounded, failed App events through the signed webhook endpoint."""
    endpoint = "/app/hook/deliveries"
    history = app.app_request("GET", endpoint + "?per_page=100")
    newest = {}
    for event in history:
        guid = event.get("guid")
        if (
            isinstance(guid, str)
            and 0 < len(guid) <= 128
            and (guid not in newest or event["id"] > newest[guid]["id"])
        ):
            newest[guid] = event

    candidates = [
        row
        for row in newest.values()
        if row.get("event") in RECOVERABLE_EVENTS
        and row.get("repository_id") in {None, repository.repo_id}
        and row.get("installation_id") in {None, repository.installation_id}
        and row.get("status") != "OK"
        and (row.get("status_code") in {None, 0, 408, 429} or row["status_code"] >= 500)
    ]
    if not candidates:
        return 0
    with engine.connect() as connection:
        recorded = set(
            connection.scalars(
                sa.select(deliveries.c.delivery_id).where(
                    deliveries.c.delivery_id.in_([row["guid"] for row in candidates])
                )
            )
        )
        blocked = set(
            connection.scalars(
                sa.select(webhook_retries.c.delivery_id).where(
                    webhook_retries.c.delivery_id.in_([row["guid"] for row in candidates]),
                    sa.or_(
                        webhook_retries.c.attempts >= 3,
                        webhook_retries.c.reserved_until > sa.func.statement_timestamp(),
                    ),
                )
            )
        )
    remaining = [row for row in candidates if row["guid"] not in recorded | blocked]
    requested = 0
    for row in sorted(remaining, key=lambda item: item["id"], reverse=True)[:12]:
        path = f"{endpoint}/{row['id']}"
        details = app.app_request("GET", path)
        payload = details["request"]["payload"]
        body = payload if isinstance(payload, str) else json.dumps(payload)
        try:
            delivery = parse_delivery(row["guid"], row["event"], body.encode("utf-8"))
        except ValueError:
            continue
        if (delivery.repo_id, delivery.installation_id, delivery.pr_number, delivery.private) != (
            repository.repo_id,
            repository.installation_id,
            number,
            False,
        ):
            continue
        if _reserve(engine, row["guid"]):
            app.app_request("POST", path + "/attempts")
            requested += 1
            if requested == 4:
                break
    return requested
