from datetime import date, datetime, timezone
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect
from sqlalchemy.exc import IntegrityError

from app.config import Settings
from app.models import (
    BankTransaction,
    GatewayPayment,
    ReconciliationException,
    Settlement,
    SettlementItem,
    StoreOrder,
    WebhookEvent,
)

EXPECTED_TABLES = {
    "store_orders",
    "gateway_payments",
    "refunds",
    "chargebacks",
    "settlements",
    "settlement_items",
    "cod_remittances",
    "bank_transactions",
    "webhook_events",
    "exceptions",
}


def test_health_ok(client):
    resp = client.get("/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert body["database"] == "ok"
    assert "version" in body


def test_all_ten_tables_created(db_engine):
    inspector = inspect(db_engine)
    tables = set(inspector.get_table_names())
    assert EXPECTED_TABLES.issubset(tables)


def test_alembic_initial_migration_upgrades_and_downgrades(tmp_path: Path):
    db_file = tmp_path / "alembic_test.db"
    db_url = f"sqlite:///{db_file.as_posix()}"

    alembic_cfg = Config(str(Path(__file__).resolve().parent.parent / "alembic.ini"))
    alembic_cfg.set_main_option("sqlalchemy.url", db_url)

    # Override env var read by alembic/env.py
    old_url = None
    import os

    old_url = os.environ.get("DATABASE_URL")
    os.environ["DATABASE_URL"] = db_url
    from app.config import get_settings

    get_settings.cache_clear()
    try:
        command.upgrade(alembic_cfg, "head")
        engine = create_engine(db_url)
        tables_after_up = set(inspect(engine).get_table_names())
        assert EXPECTED_TABLES.issubset(tables_after_up)

        command.downgrade(alembic_cfg, "base")
        tables_after_down = set(inspect(engine).get_table_names())
        assert EXPECTED_TABLES.isdisjoint(tables_after_down)
        engine.dispose()
    finally:
        if old_url is None:
            os.environ.pop("DATABASE_URL", None)
        else:
            os.environ["DATABASE_URL"] = old_url
        get_settings.cache_clear()


def test_database_url_normalization():
    s1 = Settings(database_url="postgres://u:p@host:5432/db")
    assert s1.normalized_database_url == "postgresql+psycopg://u:p@host:5432/db"

    s2 = Settings(database_url="postgresql://u:p@host:5432/db")
    assert s2.normalized_database_url == "postgresql+psycopg://u:p@host:5432/db"

    s3 = Settings(database_url="postgresql+psycopg://u:p@host:5432/db")
    assert s3.normalized_database_url == "postgresql+psycopg://u:p@host:5432/db"


def test_constraints_and_relationships(db_session):
    now = datetime.now(timezone.utc)

    order = StoreOrder(
        order_id="PG100001",
        created_at=now,
        created_date_ist=date(2026, 11, 1),
        customer_email="test@example.com",
        subtotal_paise=100000,
        discount_paise=10000,
        shipping_paise=0,
        total_paise=90000,
        payment_method="prepaid",
        gateway="razorpay",
        financial_status="paid",
        fulfillment_status="fulfilled",
        delivery_status="delivered",
        source_month=date(2026, 11, 1),
    )
    bank = BankTransaction(
        txn_date=date(2026, 11, 3),
        narration="NEFT/UTR123/RAZORPAY",
        txn_type="neft_settlement",
        extracted_ref="UTR123",
        credit_paise=87876,
        debit_paise=0,
        balance_paise=15000000,
        row_hash="hash-1",
    )
    setl = Settlement(
        settlement_id="setl_001",
        gateway="razorpay",
        utr="UTR123",
        settled_on=date(2026, 11, 3),
        gross_amount_paise=90000,
        total_fee_paise=1800,
        total_tax_paise=324,
        net_amount_paise=87876,
        bank_transaction=bank,
    )
    item = SettlementItem(
        settlement=setl,
        gateway="razorpay",
        item_type="payment",
        entity_id="pay_001",
        amount_paise=90000,
        fee_paise=1800,
        tax_paise=324,
        settled_on=date(2026, 11, 3),
    )
    pay = GatewayPayment(
        gateway="razorpay",
        payment_id="pay_001",
        order_id="PG100001",
        amount_paise=90000,
        status="captured",
        paid_at=now,
        source="csv",
    )
    wh = WebhookEvent(
        event_id="evt_001",
        event_type="payment.captured",
        gateway="razorpay",
        payment_id="pay_001",
        order_id="PG100001",
        amount_paise=90000,
        event_created_at=now,
        signature_valid=True,
        payload_json={"id": "evt_001"},
        process_status="processed",
    )
    db_session.add_all([order, bank, setl, item, pay, wh])
    db_session.commit()

    # Check non-negative exception constraint
    bad_exc = ReconciliationException(
        run_id="run_1",
        issue_type="AMOUNT_MISMATCH",
        severity="high",
        order_id="PG100001",
        payment_id="pay_001",
        amount_paise=-100,
        explanation="Invalid negative amount.",
        fingerprint="fp_bad",
    )
    db_session.add(bad_exc)
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()
