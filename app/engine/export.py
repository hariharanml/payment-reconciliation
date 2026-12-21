"""CSV export helpers for reconciliation exceptions."""
from __future__ import annotations

import csv
import io
from pathlib import Path

from app.engine.normalizers import from_paise
from app.engine.rules import ExceptionRecord, sort_exceptions

CSV_HEADER = ["issue_type", "order_id", "payment_id", "amount", "explanation"]


def render_exceptions_csv(records: list[ExceptionRecord]) -> str:
    """Render exceptions deterministically as CSV text with the exact required header."""
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(CSV_HEADER)
    for rec in sort_exceptions(records):
        amount_paise = abs(rec.amount_paise)
        writer.writerow(
            [
                rec.issue_type,
                rec.order_id,
                rec.payment_id,
                str(from_paise(amount_paise)),
                rec.explanation,
            ]
        )
    return buf.getvalue()


def export_exceptions_csv(records: list[ExceptionRecord], output_path: str | Path) -> int:
    """Write output/exceptions.csv and return the number of exception rows written."""
    path = Path(output_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    sorted_records = sort_exceptions(records)
    csv_text = render_exceptions_csv(sorted_records)
    path.write_text(csv_text, encoding="utf-8", newline="")
    return len(sorted_records)
