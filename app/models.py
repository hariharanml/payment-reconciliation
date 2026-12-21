from datetime import date, datetime, timezone

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    JSON,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base

# Use BIGSERIAL / BIGINT on PostgreSQL and INTEGER autoincrement on SQLite (for unit tests)
BigIntPK = BigInteger().with_variant(Integer(), "sqlite")
PayloadJSON = JSON().with_variant(JSONB(), "postgresql")


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class StoreOrder(Base):
    """Orders exported from the online store (store_orders.csv)."""

    __tablename__ = "store_orders"
    __table_args__ = (
        CheckConstraint(
            "payment_method IN ('prepaid', 'cod', 'none')",
            name="ck_store_orders_payment_method",
        ),
        CheckConstraint(
            "gateway IS NULL OR gateway IN ('razorpay', 'cashfree')",
            name="ck_store_orders_gateway",
        ),
        CheckConstraint(
            "financial_status IN ('paid', 'pending', 'refunded', 'partially_refunded')",
            name="ck_store_orders_financial_status",
        ),
    )

    order_id: Mapped[str] = mapped_column(Text, primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_date_ist: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    customer_email: Mapped[str] = mapped_column(Text, nullable=False)

    subtotal_paise: Mapped[int] = mapped_column(BigInteger, nullable=False)
    discount_paise: Mapped[int] = mapped_column(BigInteger, nullable=False)
    shipping_paise: Mapped[int] = mapped_column(BigInteger, nullable=False)
    total_paise: Mapped[int] = mapped_column(BigInteger, nullable=False)

    payment_method: Mapped[str] = mapped_column(Text, nullable=False)
    gateway: Mapped[str | None] = mapped_column(Text, nullable=True)
    financial_status: Mapped[str] = mapped_column(Text, nullable=False)
    fulfillment_status: Mapped[str] = mapped_column(Text, nullable=False)
    delivery_status: Mapped[str] = mapped_column(Text, nullable=False)
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    tags: Mapped[str | None] = mapped_column(Text, nullable=True)

    source_month: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    ingested_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )


class GatewayPayment(Base):
    """Normalized payment attempts from Razorpay, Cashfree, webhooks, or settlement backfill."""

    __tablename__ = "gateway_payments"
    __table_args__ = (
        UniqueConstraint("gateway", "payment_id", name="uq_gateway_payments_gw_pid"),
        Index("ix_gateway_payments_order_status", "order_id", "status"),
        CheckConstraint(
            "gateway IN ('razorpay', 'cashfree')",
            name="ck_gateway_payments_gateway",
        ),
        CheckConstraint(
            "status IN ('captured', 'failed')",
            name="ck_gateway_payments_status",
        ),
        CheckConstraint(
            "source IN ('csv', 'webhook', 'settlement_backfill')",
            name="ck_gateway_payments_source",
        ),
    )

    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True, autoincrement=True)
    gateway: Mapped[str] = mapped_column(Text, nullable=False)
    payment_id: Mapped[str] = mapped_column(Text, nullable=False)
    # Intentionally not a hard FK so prior-month / orphan receipts can be ingested and flagged
    order_id: Mapped[str | None] = mapped_column(Text, nullable=True, index=True)

    amount_paise: Mapped[int] = mapped_column(BigInteger, nullable=False)
    currency: Mapped[str] = mapped_column(Text, nullable=False, default="INR")
    status: Mapped[str] = mapped_column(Text, nullable=False)
    method: Mapped[str | None] = mapped_column(Text, nullable=True)
    fee_paise: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    tax_paise: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    paid_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    source: Mapped[str] = mapped_column(Text, nullable=False, default="csv")


class Refund(Base):
    """Refunds issued via Razorpay or Cashfree (CSV or webhook)."""

    __tablename__ = "refunds"
    __table_args__ = (
        CheckConstraint(
            "gateway IN ('razorpay', 'cashfree')",
            name="ck_refunds_gateway",
        ),
        CheckConstraint(
            "status IN ('processed', 'failed')",
            name="ck_refunds_status",
        ),
        CheckConstraint(
            "source IN ('csv', 'webhook')",
            name="ck_refunds_source",
        ),
    )

    refund_id: Mapped[str] = mapped_column(Text, primary_key=True)
    gateway: Mapped[str] = mapped_column(Text, nullable=False)
    order_id: Mapped[str] = mapped_column(Text, nullable=False, index=True)
    payment_id: Mapped[str] = mapped_column(Text, nullable=False, index=True)
    amount_paise: Mapped[int] = mapped_column(BigInteger, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    source: Mapped[str] = mapped_column(Text, nullable=False, default="csv")


class Chargeback(Base):
    """Customer disputes / chargebacks (chargebacks.csv)."""

    __tablename__ = "chargebacks"
    __table_args__ = (
        CheckConstraint(
            "gateway IN ('razorpay', 'cashfree')",
            name="ck_chargebacks_gateway",
        ),
        CheckConstraint(
            "status IN ('open', 'won', 'lost')",
            name="ck_chargebacks_status",
        ),
    )

    dispute_id: Mapped[str] = mapped_column(Text, primary_key=True)
    gateway: Mapped[str] = mapped_column(Text, nullable=False)
    payment_id: Mapped[str] = mapped_column(Text, nullable=False, index=True)
    amount_paise: Mapped[int] = mapped_column(BigInteger, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    opened_at: Mapped[date] = mapped_column(Date, nullable=False)


class BankTransaction(Base):
    """Company current account bank statement entries (bank_statement.csv)."""

    __tablename__ = "bank_transactions"
    __table_args__ = (
        CheckConstraint(
            "txn_type IN ('neft_settlement', 'imps_cod', 'other')",
            name="ck_bank_transactions_txn_type",
        ),
    )

    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True, autoincrement=True)
    txn_date: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    narration: Mapped[str] = mapped_column(Text, nullable=False)
    txn_type: Mapped[str] = mapped_column(Text, nullable=False)
    extracted_ref: Mapped[str | None] = mapped_column(Text, nullable=True, index=True)
    credit_paise: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    debit_paise: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    balance_paise: Mapped[int] = mapped_column(BigInteger, nullable=False)
    row_hash: Mapped[str] = mapped_column(Text, nullable=False, unique=True)

    settlements: Mapped[list["Settlement"]] = relationship(back_populates="bank_transaction")
    cod_remittances: Mapped[list["CodRemittance"]] = relationship(back_populates="bank_transaction")


class Settlement(Base):
    """Aggregated gateway payout batches paid to the bank as a single NEFT transfer."""

    __tablename__ = "settlements"
    __table_args__ = (
        CheckConstraint(
            "gateway IN ('razorpay', 'cashfree')",
            name="ck_settlements_gateway",
        ),
    )

    settlement_id: Mapped[str] = mapped_column(Text, primary_key=True)
    gateway: Mapped[str] = mapped_column(Text, nullable=False)
    utr: Mapped[str] = mapped_column(Text, nullable=False, unique=True, index=True)
    settled_on: Mapped[date] = mapped_column(Date, nullable=False)

    gross_amount_paise: Mapped[int] = mapped_column(BigInteger, nullable=False)
    total_fee_paise: Mapped[int] = mapped_column(BigInteger, nullable=False)
    total_tax_paise: Mapped[int] = mapped_column(BigInteger, nullable=False)
    net_amount_paise: Mapped[int] = mapped_column(BigInteger, nullable=False)

    bank_transaction_id: Mapped[int | None] = mapped_column(
        BigIntPK, ForeignKey("bank_transactions.id", ondelete="SET NULL"), nullable=True
    )

    bank_transaction: Mapped[BankTransaction | None] = relationship(back_populates="settlements")
    items: Mapped[list["SettlementItem"]] = relationship(
        back_populates="settlement", cascade="all, delete-orphan"
    )


class SettlementItem(Base):
    """Individual payment, refund, or dispute adjustment rows inside a settlement batch."""

    __tablename__ = "settlement_items"
    __table_args__ = (
        UniqueConstraint(
            "settlement_id", "item_type", "entity_id", name="uq_settlement_items_batch_type_entity"
        ),
        CheckConstraint(
            "gateway IN ('razorpay', 'cashfree')",
            name="ck_settlement_items_gateway",
        ),
        CheckConstraint(
            "item_type IN ('payment', 'refund', 'adjustment')",
            name="ck_settlement_items_item_type",
        ),
    )

    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True, autoincrement=True)
    settlement_id: Mapped[str] = mapped_column(
        Text, ForeignKey("settlements.settlement_id", ondelete="CASCADE"), nullable=False, index=True
    )
    gateway: Mapped[str] = mapped_column(Text, nullable=False)
    item_type: Mapped[str] = mapped_column(Text, nullable=False)
    entity_id: Mapped[str] = mapped_column(Text, nullable=False, index=True)

    # Signed: positive for payments, negative for refunds and dispute adjustments
    amount_paise: Mapped[int] = mapped_column(BigInteger, nullable=False)
    fee_paise: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    tax_paise: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    settled_on: Mapped[date] = mapped_column(Date, nullable=False)

    settlement: Mapped[Settlement] = relationship(back_populates="items")


class CodRemittance(Base):
    """Courier COD cash collections remitted in batches (cod_remittances.csv)."""

    __tablename__ = "cod_remittances"

    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True, autoincrement=True)
    courier: Mapped[str] = mapped_column(Text, nullable=False)
    awb: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    order_id: Mapped[str] = mapped_column(Text, nullable=False, index=True)
    cod_collected_paise: Mapped[int] = mapped_column(BigInteger, nullable=False)
    remitted_amount_paise: Mapped[int] = mapped_column(BigInteger, nullable=False)
    remittance_ref: Mapped[str] = mapped_column(Text, nullable=False, index=True)
    remittance_date: Mapped[date] = mapped_column(Date, nullable=False)
    bank_transaction_id: Mapped[int | None] = mapped_column(
        BigIntPK, ForeignKey("bank_transactions.id", ondelete="SET NULL"), nullable=True
    )

    bank_transaction: Mapped[BankTransaction | None] = relationship(
        back_populates="cod_remittances"
    )


class WebhookEvent(Base):
    """Raw inbound webhook events for audit, signature verification, and idempotency."""

    __tablename__ = "webhook_events"
    __table_args__ = (
        CheckConstraint(
            "process_status IN ('processed', 'duplicate', 'ignored_out_of_order', 'orphan', 'rejected_sig')",
            name="ck_webhook_events_process_status",
        ),
    )

    event_id: Mapped[str] = mapped_column(Text, primary_key=True)
    event_type: Mapped[str] = mapped_column(Text, nullable=False)
    gateway: Mapped[str] = mapped_column(Text, nullable=False)
    payment_id: Mapped[str | None] = mapped_column(Text, nullable=True, index=True)
    order_id: Mapped[str | None] = mapped_column(Text, nullable=True, index=True)
    refund_id: Mapped[str | None] = mapped_column(Text, nullable=True, index=True)
    amount_paise: Mapped[int | None] = mapped_column(BigInteger, nullable=True)

    event_created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )
    signature_valid: Mapped[bool] = mapped_column(Boolean, nullable=False)
    payload_json: Mapped[dict] = mapped_column(PayloadJSON, nullable=False)
    process_status: Mapped[str] = mapped_column(Text, nullable=False)
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ReconciliationException(Base):
    """Reconciliation exceptions generated per run and exported to output/exceptions.csv."""

    __tablename__ = "exceptions"
    __table_args__ = (
        CheckConstraint(
            "severity IN ('critical', 'high', 'medium', 'info')",
            name="ck_exceptions_severity",
        ),
        CheckConstraint(
            "status IN ('open', 'acknowledged', 'resolved')",
            name="ck_exceptions_status",
        ),
        CheckConstraint(
            "amount_paise >= 0",
            name="ck_exceptions_amount_non_negative",
        ),
    )

    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True, autoincrement=True)
    run_id: Mapped[str] = mapped_column(Text, nullable=False, index=True)
    issue_type: Mapped[str] = mapped_column(Text, nullable=False, index=True)
    severity: Mapped[str] = mapped_column(Text, nullable=False)
    order_id: Mapped[str] = mapped_column(Text, nullable=False, default="")
    payment_id: Mapped[str] = mapped_column(Text, nullable=False, default="")
    amount_paise: Mapped[int] = mapped_column(BigInteger, nullable=False)
    explanation: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False, default="open")
    fingerprint: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )
