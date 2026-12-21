"""Pure normalization utilities for money (paise/INR), timestamps (UTC/IST), and bank refs.

No database access and no floating-point arithmetic for money.
"""
from __future__ import annotations

import hashlib
import re
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

IST = timezone(timedelta(hours=5, minutes=30), name="IST")
TWO_PLACES = Decimal("0.01")
HUNDRED = Decimal("100")

_NEFT_UTR_RE = re.compile(r"^NEFT/(UTR\w+)/", re.IGNORECASE)
_IMPS_REF_RE = re.compile(r"^IMPS/([^/]+)/", re.IGNORECASE)

_METHOD_MAP: dict[str, str] = {
    "upi": "upi",
    "card": "card",
    "credit_card": "card",
    "debit_card": "card",
    "netbanking": "netbanking",
    "net_banking": "netbanking",
    "wallet": "wallet",
    "app": "wallet",
    "paylater": "paylater",
    "emi": "emi",
}


def to_paise(value: str | int | Decimal | float) -> int:
    """Convert a rupee amount to integer paise using Decimal ROUND_HALF_UP.

    Accepts strings such as "363.10", "0", "-1438.40", "1,199.00", or ints/Decimals.
    """
    if isinstance(value, bool):
        raise ValueError(f"Boolean is not a valid rupee amount: {value!r}")
    if isinstance(value, str):
        cleaned = value.strip().replace(",", "")
        if not cleaned:
            return 0
        raw = cleaned
    elif isinstance(value, Decimal):
        raw = value
    elif isinstance(value, int):
        raw = Decimal(value)
    else:
        # Convert float safely via str() rather than binary representation
        raw = str(value).strip()

    try:
        dec = Decimal(raw)
    except InvalidOperation as exc:
        raise ValueError(f"Invalid rupee amount: {value!r}") from exc

    return int((dec * HUNDRED).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def from_paise(paise: int) -> Decimal:
    """Convert integer paise to a quantized Decimal rupee value with 2 decimal places."""
    if isinstance(paise, bool) or not isinstance(paise, int):
        raise TypeError(f"paise must be an int, got {type(paise).__name__}")
    return (Decimal(paise) / HUNDRED).quantize(TWO_PLACES, rounding=ROUND_HALF_UP)


def webhook_amount_to_paise(amount_field: str | int | Decimal | float) -> int:
    """Convert webhook payload amount (always rupees for both gateways) to integer paise."""
    return to_paise(str(amount_field))


def parse_ist_iso(ts_str: str) -> tuple[datetime, date]:
    """Parse an ISO 8601 IST timestamp into (aware UTC datetime, IST local date)."""
    s = ts_str.strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    dt = datetime.fromisoformat(s)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=IST)
    dt_ist = dt.astimezone(IST)
    return dt_ist.astimezone(timezone.utc), dt_ist.date()


def parse_unix_utc(value: int | str) -> datetime:
    """Parse a Unix epoch timestamp (seconds) into an aware UTC datetime."""
    if isinstance(value, bool):
        raise ValueError(f"Invalid unix timestamp: {value!r}")
    epoch = int(str(value).strip())
    return datetime.fromtimestamp(epoch, tz=timezone.utc)


def parse_ist_dd_mm_yyyy_hms(ts_str: str) -> datetime:
    """Parse 'DD-MM-YYYY HH:MM:SS' in IST into an aware UTC datetime."""
    s = ts_str.strip()
    dt_naive = datetime.strptime(s, "%d-%m-%Y %H:%M:%S")
    return dt_naive.replace(tzinfo=IST).astimezone(timezone.utc)


def parse_ddmmyyyy(date_str: str) -> date:
    """Parse 'DD/MM/YYYY' into a date object (e.g. cashfree_settlements.settlement_date)."""
    return datetime.strptime(date_str.strip(), "%d/%m/%Y").date()


def parse_iso_date(date_str: str) -> date:
    """Parse 'YYYY-MM-DD' into a date object."""
    return date.fromisoformat(date_str.strip())


def parse_dd_mon_yyyy(date_str: str) -> date:
    """Parse 'DD-Mon-YYYY' into a date object (e.g. '02-Nov-2026')."""
    return datetime.strptime(date_str.strip(), "%d-%b-%Y").date()


def extract_utr_from_narration(narration: str) -> str | None:
    """Extract UTR from gateway settlement narration matching ^NEFT/(UTR\\w+)/."""
    match = _NEFT_UTR_RE.match(narration.strip())
    if not match:
        return None
    return match.group(1).upper()


def extract_ref_from_imps_narration(narration: str) -> str | None:
    """Extract COD remittance reference matching ^IMPS/([^/]+)/."""
    match = _IMPS_REF_RE.match(narration.strip())
    if not match:
        return None
    return match.group(1).strip()


def classify_bank_narration(narration: str) -> tuple[str, str | None]:
    """Classify bank narration and return (txn_type, extracted_ref)."""
    utr = extract_utr_from_narration(narration)
    if utr is not None:
        return "neft_settlement", utr
    imps_ref = extract_ref_from_imps_narration(narration)
    if imps_ref is not None:
        return "imps_cod", imps_ref
    return "other", None


def bank_row_hash(
    txn_date: date,
    narration: str,
    credit_paise: int,
    debit_paise: int,
    balance_paise: int,
) -> str:
    """Compute a deterministic SHA-256 hex digest for a bank statement row."""
    raw = "|".join(
        [
            txn_date.isoformat(),
            narration.strip(),
            str(credit_paise),
            str(debit_paise),
            str(balance_paise),
        ]
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def normalize_gateway_payment_method(method: str | None) -> str:
    """Map gateway-specific payment method/group names to canonical lowercase strings."""
    if not method:
        return "unknown"
    key = method.strip().lower().replace(" ", "_")
    return _METHOD_MAP.get(key, key)
