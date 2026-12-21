"""Initial schema for payment reconciliation (all 10 tables).

Revision ID: 0001_initial_schema
Revises:
Create Date: 2026-12-21
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "0001_initial_schema"
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

BigIntPK = sa.BigInteger().with_variant(sa.Integer(), "sqlite")
PayloadJSON = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")


def upgrade() -> None:
    op.create_table(
        "store_orders",
        sa.Column("order_id", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_date_ist", sa.Date(), nullable=False),
        sa.Column("customer_email", sa.Text(), nullable=False),
        sa.Column("subtotal_paise", sa.BigInteger(), nullable=False),
        sa.Column("discount_paise", sa.BigInteger(), nullable=False),
        sa.Column("shipping_paise", sa.BigInteger(), nullable=False),
        sa.Column("total_paise", sa.BigInteger(), nullable=False),
        sa.Column("payment_method", sa.Text(), nullable=False),
        sa.Column("gateway", sa.Text(), nullable=True),
        sa.Column("financial_status", sa.Text(), nullable=False),
        sa.Column("fulfillment_status", sa.Text(), nullable=False),
        sa.Column("delivery_status", sa.Text(), nullable=False),
        sa.Column("delivered_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("tags", sa.Text(), nullable=True),
        sa.Column("source_month", sa.Date(), nullable=False),
        sa.Column("ingested_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "payment_method IN ('prepaid', 'cod', 'none')",
            name="ck_store_orders_payment_method",
        ),
        sa.CheckConstraint(
            "gateway IS NULL OR gateway IN ('razorpay', 'cashfree')",
            name="ck_store_orders_gateway",
        ),
        sa.CheckConstraint(
            "financial_status IN ('paid', 'pending', 'refunded', 'partially_refunded')",
            name="ck_store_orders_financial_status",
        ),
        sa.PrimaryKeyConstraint("order_id"),
    )
    op.create_index("ix_store_orders_created_date_ist", "store_orders", ["created_date_ist"])
    op.create_index("ix_store_orders_source_month", "store_orders", ["source_month"])

    op.create_table(
        "gateway_payments",
        sa.Column("id", BigIntPK, autoincrement=True, nullable=False),
        sa.Column("gateway", sa.Text(), nullable=False),
        sa.Column("payment_id", sa.Text(), nullable=False),
        sa.Column("order_id", sa.Text(), nullable=True),
        sa.Column("amount_paise", sa.BigInteger(), nullable=False),
        sa.Column("currency", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("method", sa.Text(), nullable=True),
        sa.Column("fee_paise", sa.BigInteger(), nullable=False),
        sa.Column("tax_paise", sa.BigInteger(), nullable=False),
        sa.Column("paid_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("source", sa.Text(), nullable=False),
        sa.CheckConstraint("gateway IN ('razorpay', 'cashfree')", name="ck_gateway_payments_gateway"),
        sa.CheckConstraint("status IN ('captured', 'failed')", name="ck_gateway_payments_status"),
        sa.CheckConstraint(
            "source IN ('csv', 'webhook', 'settlement_backfill')",
            name="ck_gateway_payments_source",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("gateway", "payment_id", name="uq_gateway_payments_gw_pid"),
    )
    op.create_index("ix_gateway_payments_order_id", "gateway_payments", ["order_id"])
    op.create_index(
        "ix_gateway_payments_order_status", "gateway_payments", ["order_id", "status"]
    )

    op.create_table(
        "refunds",
        sa.Column("refund_id", sa.Text(), nullable=False),
        sa.Column("gateway", sa.Text(), nullable=False),
        sa.Column("order_id", sa.Text(), nullable=False),
        sa.Column("payment_id", sa.Text(), nullable=False),
        sa.Column("amount_paise", sa.BigInteger(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("source", sa.Text(), nullable=False),
        sa.CheckConstraint("gateway IN ('razorpay', 'cashfree')", name="ck_refunds_gateway"),
        sa.CheckConstraint("status IN ('processed', 'failed')", name="ck_refunds_status"),
        sa.CheckConstraint("source IN ('csv', 'webhook')", name="ck_refunds_source"),
        sa.PrimaryKeyConstraint("refund_id"),
    )
    op.create_index("ix_refunds_order_id", "refunds", ["order_id"])
    op.create_index("ix_refunds_payment_id", "refunds", ["payment_id"])

    op.create_table(
        "chargebacks",
        sa.Column("dispute_id", sa.Text(), nullable=False),
        sa.Column("gateway", sa.Text(), nullable=False),
        sa.Column("payment_id", sa.Text(), nullable=False),
        sa.Column("amount_paise", sa.BigInteger(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("opened_at", sa.Date(), nullable=False),
        sa.CheckConstraint("gateway IN ('razorpay', 'cashfree')", name="ck_chargebacks_gateway"),
        sa.CheckConstraint("status IN ('open', 'won', 'lost')", name="ck_chargebacks_status"),
        sa.PrimaryKeyConstraint("dispute_id"),
    )
    op.create_index("ix_chargebacks_payment_id", "chargebacks", ["payment_id"])

    op.create_table(
        "bank_transactions",
        sa.Column("id", BigIntPK, autoincrement=True, nullable=False),
        sa.Column("txn_date", sa.Date(), nullable=False),
        sa.Column("narration", sa.Text(), nullable=False),
        sa.Column("txn_type", sa.Text(), nullable=False),
        sa.Column("extracted_ref", sa.Text(), nullable=True),
        sa.Column("credit_paise", sa.BigInteger(), nullable=False),
        sa.Column("debit_paise", sa.BigInteger(), nullable=False),
        sa.Column("balance_paise", sa.BigInteger(), nullable=False),
        sa.Column("row_hash", sa.Text(), nullable=False),
        sa.CheckConstraint(
            "txn_type IN ('neft_settlement', 'imps_cod', 'other')",
            name="ck_bank_transactions_txn_type",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("row_hash"),
    )
    op.create_index("ix_bank_transactions_txn_date", "bank_transactions", ["txn_date"])
    op.create_index("ix_bank_transactions_extracted_ref", "bank_transactions", ["extracted_ref"])

    op.create_table(
        "settlements",
        sa.Column("settlement_id", sa.Text(), nullable=False),
        sa.Column("gateway", sa.Text(), nullable=False),
        sa.Column("utr", sa.Text(), nullable=False),
        sa.Column("settled_on", sa.Date(), nullable=False),
        sa.Column("gross_amount_paise", sa.BigInteger(), nullable=False),
        sa.Column("total_fee_paise", sa.BigInteger(), nullable=False),
        sa.Column("total_tax_paise", sa.BigInteger(), nullable=False),
        sa.Column("net_amount_paise", sa.BigInteger(), nullable=False),
        sa.Column("bank_transaction_id", BigIntPK, nullable=True),
        sa.CheckConstraint("gateway IN ('razorpay', 'cashfree')", name="ck_settlements_gateway"),
        sa.ForeignKeyConstraint(
            ["bank_transaction_id"], ["bank_transactions.id"], ondelete="SET NULL"
        ),
        sa.PrimaryKeyConstraint("settlement_id"),
        sa.UniqueConstraint("utr"),
    )
    op.create_index("ix_settlements_utr", "settlements", ["utr"])

    op.create_table(
        "settlement_items",
        sa.Column("id", BigIntPK, autoincrement=True, nullable=False),
        sa.Column("settlement_id", sa.Text(), nullable=False),
        sa.Column("gateway", sa.Text(), nullable=False),
        sa.Column("item_type", sa.Text(), nullable=False),
        sa.Column("entity_id", sa.Text(), nullable=False),
        sa.Column("amount_paise", sa.BigInteger(), nullable=False),
        sa.Column("fee_paise", sa.BigInteger(), nullable=False),
        sa.Column("tax_paise", sa.BigInteger(), nullable=False),
        sa.Column("settled_on", sa.Date(), nullable=False),
        sa.CheckConstraint(
            "gateway IN ('razorpay', 'cashfree')", name="ck_settlement_items_gateway"
        ),
        sa.CheckConstraint(
            "item_type IN ('payment', 'refund', 'adjustment')",
            name="ck_settlement_items_item_type",
        ),
        sa.ForeignKeyConstraint(
            ["settlement_id"], ["settlements.settlement_id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "settlement_id", "item_type", "entity_id", name="uq_settlement_items_batch_type_entity"
        ),
    )
    op.create_index("ix_settlement_items_settlement_id", "settlement_items", ["settlement_id"])
    op.create_index("ix_settlement_items_entity_id", "settlement_items", ["entity_id"])

    op.create_table(
        "cod_remittances",
        sa.Column("id", BigIntPK, autoincrement=True, nullable=False),
        sa.Column("courier", sa.Text(), nullable=False),
        sa.Column("awb", sa.Text(), nullable=False),
        sa.Column("order_id", sa.Text(), nullable=False),
        sa.Column("cod_collected_paise", sa.BigInteger(), nullable=False),
        sa.Column("remitted_amount_paise", sa.BigInteger(), nullable=False),
        sa.Column("remittance_ref", sa.Text(), nullable=False),
        sa.Column("remittance_date", sa.Date(), nullable=False),
        sa.Column("bank_transaction_id", BigIntPK, nullable=True),
        sa.ForeignKeyConstraint(
            ["bank_transaction_id"], ["bank_transactions.id"], ondelete="SET NULL"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("awb"),
    )
    op.create_index("ix_cod_remittances_order_id", "cod_remittances", ["order_id"])
    op.create_index("ix_cod_remittances_remittance_ref", "cod_remittances", ["remittance_ref"])

    op.create_table(
        "webhook_events",
        sa.Column("event_id", sa.Text(), nullable=False),
        sa.Column("event_type", sa.Text(), nullable=False),
        sa.Column("gateway", sa.Text(), nullable=False),
        sa.Column("payment_id", sa.Text(), nullable=True),
        sa.Column("order_id", sa.Text(), nullable=True),
        sa.Column("refund_id", sa.Text(), nullable=True),
        sa.Column("amount_paise", sa.BigInteger(), nullable=True),
        sa.Column("event_created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("signature_valid", sa.Boolean(), nullable=False),
        sa.Column("payload_json", PayloadJSON, nullable=False),
        sa.Column("process_status", sa.Text(), nullable=False),
        sa.Column("processed_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "process_status IN ('processed', 'duplicate', 'ignored_out_of_order', 'orphan', 'rejected_sig')",
            name="ck_webhook_events_process_status",
        ),
        sa.PrimaryKeyConstraint("event_id"),
    )
    op.create_index("ix_webhook_events_payment_id", "webhook_events", ["payment_id"])
    op.create_index("ix_webhook_events_order_id", "webhook_events", ["order_id"])
    op.create_index("ix_webhook_events_refund_id", "webhook_events", ["refund_id"])

    op.create_table(
        "exceptions",
        sa.Column("id", BigIntPK, autoincrement=True, nullable=False),
        sa.Column("run_id", sa.Text(), nullable=False),
        sa.Column("issue_type", sa.Text(), nullable=False),
        sa.Column("severity", sa.Text(), nullable=False),
        sa.Column("order_id", sa.Text(), nullable=False),
        sa.Column("payment_id", sa.Text(), nullable=False),
        sa.Column("amount_paise", sa.BigInteger(), nullable=False),
        sa.Column("explanation", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("fingerprint", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "severity IN ('critical', 'high', 'medium', 'info')",
            name="ck_exceptions_severity",
        ),
        sa.CheckConstraint(
            "status IN ('open', 'acknowledged', 'resolved')",
            name="ck_exceptions_status",
        ),
        sa.CheckConstraint("amount_paise >= 0", name="ck_exceptions_amount_non_negative"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("fingerprint"),
    )
    op.create_index("ix_exceptions_run_id", "exceptions", ["run_id"])
    op.create_index("ix_exceptions_issue_type", "exceptions", ["issue_type"])


def downgrade() -> None:
    op.drop_index("ix_exceptions_issue_type", table_name="exceptions")
    op.drop_index("ix_exceptions_run_id", table_name="exceptions")
    op.drop_table("exceptions")

    op.drop_index("ix_webhook_events_refund_id", table_name="webhook_events")
    op.drop_index("ix_webhook_events_order_id", table_name="webhook_events")
    op.drop_index("ix_webhook_events_payment_id", table_name="webhook_events")
    op.drop_table("webhook_events")

    op.drop_index("ix_cod_remittances_remittance_ref", table_name="cod_remittances")
    op.drop_index("ix_cod_remittances_order_id", table_name="cod_remittances")
    op.drop_table("cod_remittances")

    op.drop_index("ix_settlement_items_entity_id", table_name="settlement_items")
    op.drop_index("ix_settlement_items_settlement_id", table_name="settlement_items")
    op.drop_table("settlement_items")

    op.drop_index("ix_settlements_utr", table_name="settlements")
    op.drop_table("settlements")

    op.drop_index("ix_bank_transactions_extracted_ref", table_name="bank_transactions")
    op.drop_index("ix_bank_transactions_txn_date", table_name="bank_transactions")
    op.drop_table("bank_transactions")

    op.drop_index("ix_chargebacks_payment_id", table_name="chargebacks")
    op.drop_table("chargebacks")

    op.drop_index("ix_refunds_payment_id", table_name="refunds")
    op.drop_index("ix_refunds_order_id", table_name="refunds")
    op.drop_table("refunds")

    op.drop_index("ix_gateway_payments_order_status", table_name="gateway_payments")
    op.drop_index("ix_gateway_payments_order_id", table_name="gateway_payments")
    op.drop_table("gateway_payments")

    op.drop_index("ix_store_orders_source_month", table_name="store_orders")
    op.drop_index("ix_store_orders_created_date_ist", table_name="store_orders")
    op.drop_table("store_orders")
