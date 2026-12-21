import json
import random
from datetime import date, datetime, timezone
from pathlib import Path

from sqlalchemy import func, select

from app.config import get_settings
from app.engine.webhook import compute_signature
from app.models import GatewayPayment, Refund, StoreOrder, WebhookEvent

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
TEST_SECRET = "test-secret"


def _post_event(client, evt: dict, secret: str = TEST_SECRET, sig_override: str | None = None):
    body = json.dumps(evt, separators=(",", ":")).encode("utf-8")
    sig = sig_override if sig_override is not None else compute_signature(secret, body)
    return client.post(
        "/webhooks/payments",
        content=body,
        headers={
            "Content-Type": "application/json",
            "X-Event-Id": evt["id"],
            "X-Signature": sig,
        },
    )


def _seed_order(db_session, order_id: str, total_paise: int = 79920):
    now = datetime(2026, 11, 1, 0, 1, tzinfo=timezone.utc)
    db_session.add(
        StoreOrder(
            order_id=order_id,
            created_at=now,
            created_date_ist=date(2026, 11, 1),
            customer_email="buyer@example.com",
            subtotal_paise=total_paise,
            discount_paise=0,
            shipping_paise=0,
            total_paise=total_paise,
            payment_method="prepaid",
            gateway="razorpay",
            financial_status="paid",
            fulfillment_status="fulfilled",
            delivery_status="delivered",
            source_month=date(2026, 11, 1),
        )
    )
    db_session.commit()


def test_webhook_valid_and_converts_rupees_to_paise(client, db_session):
    _seed_order(db_session, "PG101533", 79920)
    evt = {
        "id": "evt_ok_1",
        "type": "payment.captured",
        "created_at": "2026-11-01T00:02:18+05:30",
        "data": {
            "gateway": "razorpay",
            "payment_id": "pay_123",
            "order_id": "PG101533",
            "amount": 799.2,
        },
    }
    resp = _post_event(client, evt)
    assert resp.status_code == 200
    assert resp.json()["status"] == "processed"

    pay = db_session.scalar(select(GatewayPayment).where(GatewayPayment.payment_id == "pay_123"))
    assert pay is not None
    assert pay.amount_paise == 79920
    assert isinstance(pay.amount_paise, int)
    assert pay.status == "captured"
    assert pay.source == "webhook"


def test_webhook_rejects_bad_and_missing_signature(client, db_session):
    evt = {
        "id": "evt_forged_000001",
        "type": "payment.captured",
        "created_at": "2026-11-01T00:02:18+05:30",
        "data": {
            "gateway": "razorpay",
            "payment_id": "pay_FORGED000000001",
            "order_id": "PG100001",
            "amount": 99999.0,
        },
    }
    r1 = _post_event(client, evt, secret=TEST_SECRET + "x")
    assert r1.status_code == 401
    r2 = _post_event(client, evt, sig_override="")
    assert r2.status_code == 401

    assert db_session.scalar(
        select(GatewayPayment).where(GatewayPayment.payment_id == "pay_FORGED000000001")
    ) is None
    logged = db_session.get(WebhookEvent, "evt_forged_000001")
    assert logged is not None
    assert logged.signature_valid is False
    assert logged.process_status == "rejected_sig"


def test_webhook_idempotent_duplicate_event_id(client, db_session):
    _seed_order(db_session, "PG200", 50000)
    evt = {
        "id": "evt_dup_1",
        "type": "payment.captured",
        "created_at": "2026-11-02T10:00:00+05:30",
        "data": {
            "gateway": "cashfree",
            "payment_id": "cf_200",
            "order_id": "PG200",
            "amount": 500.0,
        },
    }
    assert _post_event(client, evt).status_code == 200
    r2 = _post_event(client, evt)
    assert r2.status_code == 200
    assert r2.json()["status"] == "duplicate"

    count = db_session.scalar(
        select(func.count()).select_from(GatewayPayment).where(GatewayPayment.payment_id == "cf_200")
    )
    assert count == 1


def test_webhook_monotonic_out_of_order_guards(client, db_session):
    _seed_order(db_session, "PG300", 60000)
    # Capture arrives first, failed arrives late -> must stay captured
    assert _post_event(
        client,
        {
            "id": "evt_cap_first",
            "type": "payment.captured",
            "created_at": "2026-11-02T10:05:00+05:30",
            "data": {"gateway": "razorpay", "payment_id": "pay_300", "order_id": "PG300", "amount": 600.0},
        },
    ).status_code == 200
    r_late = _post_event(
        client,
        {
            "id": "evt_fail_late",
            "type": "payment.failed",
            "created_at": "2026-11-02T10:01:00+05:30",
            "data": {"gateway": "razorpay", "payment_id": "pay_300", "order_id": "PG300", "amount": 600.0},
        },
    )
    assert r_late.status_code == 200
    assert r_late.json()["status"] == "ignored_out_of_order"
    pay = db_session.scalar(select(GatewayPayment).where(GatewayPayment.payment_id == "pay_300"))
    assert pay.status == "captured"

    # Refund processed arrives first, refund failed arrives late -> must stay processed
    assert _post_event(
        client,
        {
            "id": "evt_rf_ok",
            "type": "refund.processed",
            "created_at": "2026-11-05T10:05:00+05:30",
            "data": {
                "gateway": "razorpay",
                "refund_id": "rf_300",
                "payment_id": "pay_300",
                "order_id": "PG300",
                "amount": 200.0,
            },
        },
    ).status_code == 200
    r_rf_late = _post_event(
        client,
        {
            "id": "evt_rf_fail_late",
            "type": "refund.failed",
            "created_at": "2026-11-05T10:01:00+05:30",
            "data": {
                "gateway": "razorpay",
                "refund_id": "rf_300",
                "payment_id": "pay_300",
                "order_id": "PG300",
                "amount": 200.0,
            },
        },
    )
    assert r_rf_late.status_code == 200
    assert r_rf_late.json()["status"] == "ignored_out_of_order"
    rf = db_session.get(Refund, "rf_300")
    assert rf.status == "processed"


def test_webhook_replay_matches_emitter_behavior(client, db_session):
    """Replay a slice of webhook_events.jsonl with out-of-order swaps, duplicates, and 1 forged event."""
    get_settings.cache_clear()
    raw = [json.loads(line) for line in open(DATA_DIR / "webhook_events.jsonl", encoding="utf-8")][:120]
    rng = random.Random(7)
    events = []
    for i, e in enumerate(raw):
        data = {k: v for k, v in e.items() if k not in ("event", "at")}
        events.append({"id": f"evt_7_{i:06d}", "type": e["event"], "created_at": e["at"], "data": data})

    queue = [(evt, False) for evt in events]
    for _ in range(max(1, len(events) // 40)):
        i = rng.randrange(len(queue) - 1)
        j = min(len(queue) - 1, i + rng.randint(1, 25))
        queue[i], queue[j] = queue[j], queue[i]
    for evt in rng.sample(events, max(1, len(events) // 30)):
        queue.insert(min(len(queue), rng.randrange(len(queue)) + 1), (evt, False))
    forged = {
        "id": "evt_forged_replay",
        "type": "payment.captured",
        "created_at": events[0]["created_at"],
        "data": {
            "gateway": "razorpay",
            "payment_id": "pay_FORGED_REPLAY",
            "order_id": "PG100001",
            "amount": 99999.0,
        },
    }
    queue.insert(len(queue) // 2, (forged, True))

    ok = rejected = 0
    for evt, tamper in queue:
        resp = _post_event(client, evt, secret=TEST_SECRET + "x" if tamper else TEST_SECRET)
        if resp.status_code == 200:
            ok += 1
        elif resp.status_code == 401:
            rejected += 1
        else:
            raise AssertionError(f"Unexpected status {resp.status_code}: {resp.text}")

    assert rejected == 1
    assert ok == len(queue) - 1
    assert db_session.scalar(
        select(GatewayPayment).where(GatewayPayment.payment_id == "pay_FORGED_REPLAY")
    ) is None
    unique_events = db_session.scalar(
        select(func.count()).select_from(WebhookEvent).where(WebhookEvent.signature_valid.is_(True))
    )
    assert unique_events == len(events)
