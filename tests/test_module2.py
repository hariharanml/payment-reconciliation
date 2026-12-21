from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path

import pytest

from app.engine.loaders import (
    LoaderValidationError,
    load_bank_statement,
    load_cashfree_payments,
    load_cashfree_settlements,
    load_chargebacks,
    load_cod_remittances,
    load_razorpay_payments,
    load_razorpay_settlements,
    load_refunds,
    load_store_orders,
    load_webhook_events_jsonl,
)
from app.engine.normalizers import (
    bank_row_hash,
    classify_bank_narration,
    extract_ref_from_imps_narration,
    extract_utr_from_narration,
    from_paise,
    normalize_gateway_payment_method,
    parse_dd_mon_yyyy,
    parse_ddmmyyyy,
    parse_iso_date,
    parse_ist_dd_mm_yyyy_hms,
    parse_ist_iso,
    parse_unix_utc,
    to_paise,
    webhook_amount_to_paise,
)

DATA_DIR = Path(__file__).resolve().parent.parent / "data"


# --- Normalizer unit tests ---


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("363.10", 36310),
        ("0", 0),
        ("", 0),
        ("-1438.40", -143840),
        ("1,199.00", 119900),
        ("799.2", 79920),
        ("100.005", 10001),  # ROUND_HALF_UP
        (Decimal("49.50"), 4950),
        (250, 25000),
    ],
)
def test_to_paise_edge_cases(raw, expected):
    result = to_paise(raw)
    assert isinstance(result, int)
    assert result == expected


def test_webhook_amount_to_paise():
    assert webhook_amount_to_paise("799.2") == 79920
    assert webhook_amount_to_paise(799.2) == 79920
    assert webhook_amount_to_paise("1438.20") == 143820


def test_paise_round_trip():
    for paise in [0, 1, 99, 100, 36310, 119900, -143840, 123456789]:
        rupees = from_paise(paise)
        assert isinstance(rupees, Decimal)
        assert to_paise(str(rupees)) == paise


def test_to_paise_rejects_invalid():
    with pytest.raises(ValueError):
        to_paise("not-a-number")
    with pytest.raises(ValueError):
        to_paise(True)


def test_parse_ist_iso_boundary():
    utc_dt, ist_date = parse_ist_iso("2026-11-01T00:00:00+05:30")
    assert utc_dt == datetime(2026, 10, 31, 18, 30, 0, tzinfo=timezone.utc)
    assert utc_dt.tzinfo == timezone.utc
    assert ist_date == date(2026, 11, 1)


def test_parse_unix_utc():
    dt = parse_unix_utc(1793489711)
    assert dt.tzinfo == timezone.utc
    assert dt.year == 2026
    assert parse_unix_utc("1793489711") == dt


def test_parse_ist_dd_mm_yyyy_hms():
    dt = parse_ist_dd_mm_yyyy_hms("01-11-2026 00:23:16")
    assert dt == datetime(2026, 10, 31, 18, 53, 16, tzinfo=timezone.utc)


def test_date_parsers():
    assert parse_ddmmyyyy("02/11/2026") == date(2026, 11, 2)
    assert parse_iso_date("2026-11-03") == date(2026, 11, 3)
    assert parse_dd_mon_yyyy("02-Nov-2026") == date(2026, 11, 2)


def test_narration_extractors_and_classifier():
    neft = "NEFT/UTR128753348080/CASHFREE PAYMENTS INDIA"
    assert extract_utr_from_narration(neft) == "UTR128753348080"
    assert extract_utr_from_narration("neft/utr999abc/RAZORPAY") == "UTR999ABC"
    assert extract_utr_from_narration("NEFT/VENDOR PAYMENT/PACKAGING") is None
    assert classify_bank_narration(neft) == ("neft_settlement", "UTR128753348080")

    imps = "IMPS/XPR-REM-81364/XPRESSBEES COD REMIT"
    assert extract_ref_from_imps_narration(imps) == "XPR-REM-81364"
    assert extract_ref_from_imps_narration("RTGS/ADS/META") is None
    assert classify_bank_narration(imps) == ("imps_cod", "XPR-REM-81364")

    assert classify_bank_narration("ACH/GST PAYMENT") == ("other", None)


def test_bank_row_hash_uniqueness():
    h1 = bank_row_hash(date(2026, 11, 2), "NEFT/UTR1/RP", 10000, 0, 50000)
    h2 = bank_row_hash(date(2026, 11, 2), "NEFT/UTR1/RP", 10000, 0, 50000)
    h3 = bank_row_hash(date(2026, 11, 2), "NEFT/UTR1/RP", 10000, 0, 60000)
    assert h1 == h2
    assert h1 != h3
    assert len(h1) == 64


def test_normalize_gateway_payment_method():
    assert normalize_gateway_payment_method("credit_card") == "card"
    assert normalize_gateway_payment_method("debit_card") == "card"
    assert normalize_gateway_payment_method("net_banking") == "netbanking"
    assert normalize_gateway_payment_method("UPI") == "upi"
    assert normalize_gateway_payment_method("") == "unknown"


# --- Loader validation & CSV smoke tests ---


def test_loader_missing_headers_raises():
    bad_csv = b"order_id,total\nPG1,100.00\n"
    with pytest.raises(LoaderValidationError, match="missing required columns"):
        load_store_orders(bad_csv)


def test_loader_handles_bom_crlf_and_blank_lines():
    raw = (
        "\ufeffdispute_id,gateway,payment_id,amount,reason,status,opened_at\r\n"
        "\r\n"
        "disp_1,razorpay,pay_1,\"1,199.00\",fraudulent,open,2026-11-20 \r\n"
    ).encode("utf-8")
    rows = load_chargebacks(raw)
    assert len(rows) == 1
    assert rows[0]["amount_paise"] == 119900
    assert isinstance(rows[0]["amount_paise"], int)


def test_all_real_csv_loaders_and_int_paise():
    orders = load_store_orders(DATA_DIR / "store_orders.csv")
    assert len(orders) > 0
    assert isinstance(orders[0]["total_paise"], int)
    assert isinstance(orders[0]["subtotal_paise"], int)
    assert orders[0]["created_at"].tzinfo == timezone.utc
    assert isinstance(orders[0]["created_date_ist"], date)

    rzp_pay = load_razorpay_payments(DATA_DIR / "razorpay_payments.csv")
    assert len(rzp_pay) > 0
    assert isinstance(rzp_pay[0]["amount_paise"], int)
    assert isinstance(rzp_pay[0]["fee_paise"], int)
    assert rzp_pay[0]["paid_at"].tzinfo == timezone.utc

    cf_pay = load_cashfree_payments(DATA_DIR / "cashfree_payments.csv")
    assert len(cf_pay) > 0
    assert isinstance(cf_pay[0]["amount_paise"], int)
    assert isinstance(cf_pay[0]["tax_paise"], int)
    assert cf_pay[0]["paid_at"].tzinfo == timezone.utc

    refunds = load_refunds(DATA_DIR / "refunds.csv")
    assert len(refunds) > 0
    assert isinstance(refunds[0]["amount_paise"], int)

    chargebacks = load_chargebacks(DATA_DIR / "chargebacks.csv")
    assert len(chargebacks) > 0
    assert isinstance(chargebacks[0]["amount_paise"], int)

    rzp_setl = load_razorpay_settlements(DATA_DIR / "razorpay_settlements.csv")
    assert len(rzp_setl) > 0
    assert isinstance(rzp_setl[0]["amount_paise"], int)

    cf_setl = load_cashfree_settlements(DATA_DIR / "cashfree_settlements.csv")
    assert len(cf_setl) > 0
    assert isinstance(cf_setl[0]["amount_paise"], int)

    cod_rem = load_cod_remittances(DATA_DIR / "cod_remittances.csv")
    assert len(cod_rem) > 0
    assert isinstance(cod_rem[0]["cod_collected_paise"], int)
    assert isinstance(cod_rem[0]["remitted_amount_paise"], int)

    bank = load_bank_statement(DATA_DIR / "bank_statement.csv")
    assert len(bank) > 0
    assert isinstance(bank[0]["credit_paise"], int)
    assert isinstance(bank[0]["debit_paise"], int)
    assert isinstance(bank[0]["balance_paise"], int)

    webhooks = load_webhook_events_jsonl(DATA_DIR / "webhook_events.jsonl")
    assert len(webhooks) > 0
    assert isinstance(webhooks[0]["amount_paise"], int)
