"""HTML and plain-text digest renderers for reconciliation summaries."""
from __future__ import annotations

import html as html_lib
from typing import Any


def render_digest_html(
    totals: dict[str, Any],
    exception_counts: dict[str, int],
    dashboard_url: str = "http://localhost:8000",
    period_label: str = "November 2026",
) -> str:
    """Render a concise HTML summary email for the tie-out waterfall and exceptions."""
    total_excs = sum(exception_counts.values())
    rows_html = "\n".join(
        f"<tr><td style='padding:6px 10px;border-bottom:1px solid #e5e7eb;font-family:monospace;'>"
        f"{html_lib.escape(issue_type)}</td>"
        f"<td style='padding:6px 10px;border-bottom:1px solid #e5e7eb;text-align:right;'>{cnt}</td></tr>"
        for issue_type, cnt in sorted(exception_counts.items())
    )
    if not rows_html:
        rows_html = "<tr><td colspan='2' style='padding:8px 10px;color:#6b7280;'>No exceptions found.</td></tr>"

    delta_color = "#15803d" if totals.get("unexplained_delta_paise") == 0 else "#b91c1c"
    safe_url = html_lib.escape(dashboard_url)

    return f"""<!DOCTYPE html>
<html>
<body style="font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;color:#1f2937;line-height:1.45;margin:0;padding:16px;background:#f9fafb;">
  <div style="max-width:640px;margin:0 auto;background:#ffffff;border:1px solid #e5e7eb;border-radius:8px;padding:20px;">
    <h2 style="margin:0 0 8px;">Payment Reconciliation Digest — {html_lib.escape(period_label)}</h2>
    <p style="margin:0 0 16px;color:#4b5563;">Net-bank-cash waterfall tie-out and exception breakdown ({total_excs} total exceptions).</p>

    <table style="width:100%;border-collapse:collapse;margin-bottom:18px;">
      <thead>
        <tr>
          <th style="text-align:left;padding:6px 10px;border-bottom:2px solid #e5e7eb;">Waterfall Component</th>
          <th style="text-align:right;padding:6px 10px;border-bottom:2px solid #e5e7eb;">Amount (INR)</th>
        </tr>
      </thead>
      <tbody>
        <tr><td style="padding:6px 10px;border-bottom:1px solid #f3f4f6;">Gross Expected Sales</td><td style="padding:6px 10px;border-bottom:1px solid #f3f4f6;text-align:right;">&#8377;{html_lib.escape(str(totals['expected_inr']))}</td></tr>
        <tr><td style="padding:6px 10px;border-bottom:1px solid #f3f4f6;">Fees &amp; GST</td><td style="padding:6px 10px;border-bottom:1px solid #f3f4f6;text-align:right;">&#8377;{html_lib.escape(str(totals['fees_tax_inr']))}</td></tr>
        <tr><td style="padding:6px 10px;border-bottom:1px solid #f3f4f6;">Settled Refunds</td><td style="padding:6px 10px;border-bottom:1px solid #f3f4f6;text-align:right;">&#8377;{html_lib.escape(str(totals['refunds_inr']))}</td></tr>
        <tr><td style="padding:6px 10px;border-bottom:1px solid #f3f4f6;">Chargeback Adjustments</td><td style="padding:6px 10px;border-bottom:1px solid #f3f4f6;text-align:right;">&#8377;{html_lib.escape(str(totals['chargebacks_inr']))}</td></tr>
        <tr><td style="padding:6px 10px;border-bottom:1px solid #f3f4f6;">In Transit (T+2 / T+10)</td><td style="padding:6px 10px;border-bottom:1px solid #f3f4f6;text-align:right;">&#8377;{html_lib.escape(str(totals['in_transit_inr']))}</td></tr>
        <tr><td style="padding:6px 10px;border-bottom:1px solid #f3f4f6;">Explained Exceptions</td><td style="padding:6px 10px;border-bottom:1px solid #f3f4f6;text-align:right;">&#8377;{html_lib.escape(str(totals['explained_exceptions_inr']))}</td></tr>
        <tr><td style="padding:6px 10px;border-bottom:1px solid #e5e7eb;font-weight:700;">Net Bank Received</td><td style="padding:6px 10px;border-bottom:1px solid #e5e7eb;text-align:right;font-weight:700;">&#8377;{html_lib.escape(str(totals['received_inr']))}</td></tr>
        <tr><td style="padding:6px 10px;font-weight:700;">Unexplained Delta</td><td style="padding:6px 10px;text-align:right;font-weight:700;color:{delta_color};">&#8377;{html_lib.escape(str(totals['unexplained_delta_inr']))}</td></tr>
      </tbody>
    </table>

    <h3 style="margin:18px 0 8px;">Exceptions by Issue Type</h3>
    <table style="width:100%;border-collapse:collapse;margin-bottom:18px;">
      <thead>
        <tr>
          <th style="text-align:left;padding:6px 10px;border-bottom:2px solid #e5e7eb;">Issue Type</th>
          <th style="text-align:right;padding:6px 10px;border-bottom:2px solid #e5e7eb;">Count</th>
        </tr>
      </thead>
      <tbody>{rows_html}</tbody>
    </table>

    <p style="margin:16px 0 0;">
      <a href="{safe_url}" style="display:inline-block;background:#1d4ed8;color:#ffffff;text-decoration:none;padding:8px 14px;border-radius:6px;font-weight:600;">Open Dashboard</a>
    </p>
  </div>
</body>
</html>"""


def render_digest_text(
    totals: dict[str, Any],
    exception_counts: dict[str, int],
    dashboard_url: str = "http://localhost:8000",
    period_label: str = "November 2026",
) -> str:
    """Plain-text fallback for the reconciliation digest email."""
    lines = [
        f"Payment Reconciliation Digest - {period_label}",
        "=" * 48,
        f"Gross Expected Sales   : INR {totals['expected_inr']}",
        f"Fees & GST             : INR {totals['fees_tax_inr']}",
        f"Settled Refunds        : INR {totals['refunds_inr']}",
        f"Chargeback Adjustments : INR {totals['chargebacks_inr']}",
        f"In Transit (T+2/T+10)  : INR {totals['in_transit_inr']}",
        f"Explained Exceptions   : INR {totals['explained_exceptions_inr']}",
        f"Net Bank Received      : INR {totals['received_inr']}",
        f"Unexplained Delta      : INR {totals['unexplained_delta_inr']}",
        "",
        f"Exceptions ({sum(exception_counts.values())} total):",
    ]
    for issue_type, cnt in sorted(exception_counts.items()):
        lines.append(f"  - {issue_type}: {cnt}")
    lines.extend(["", f"Dashboard: {dashboard_url}"])
    return "\n".join(lines)
