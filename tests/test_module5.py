import csv
import io
from pathlib import Path

from sqlalchemy import func, select

from app.engine.export import CSV_HEADER
from app.models import ReconciliationException

DATA_DIR = Path(__file__).resolve().parent.parent / "data"


def test_dashboard_renders_totals_and_counts(client):
    resp = client.get("/")
    assert resp.status_code == 200
    assert "5480521.05" in resp.text
    assert "Unexplained Delta" in resp.text
    assert "AMOUNT_MISMATCH" in resp.text
    assert "TIED OUT" in resp.text


def test_api_totals_returns_expected_waterfall(client):
    resp = client.get("/api/totals")
    assert resp.status_code == 200
    data = resp.json()
    assert data["expected_paise"] == 548052105
    assert data["unexplained_delta_paise"] == 0
    assert data["expected_inr"] == "5480521.05"
    assert data["received_inr"] == "5084720.13"


def test_api_exceptions_filter_and_pagination(client):
    r_all = client.get("/api/exceptions?page=1&page_size=10")
    assert r_all.status_code == 200
    body = r_all.json()
    assert body["total"] == 66
    assert len(body["items"]) == 10

    r_filt = client.get("/api/exceptions?issue_type=AMOUNT_MISMATCH")
    assert r_filt.status_code == 200
    fbody = r_filt.json()
    assert fbody["total"] == 5
    assert all(item["issue_type"] == "AMOUNT_MISMATCH" for item in fbody["items"])


def test_api_exceptions_export_streams_csv(client):
    resp = client.get("/api/exceptions/export")
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/csv")
    rows = list(csv.reader(io.StringIO(resp.text)))
    assert rows[0] == CSV_HEADER
    assert len(rows) == 67


def test_ingest_csv_valid_and_error_cases(client):
    # Valid upload
    raw_cb = (DATA_DIR / "chargebacks.csv").read_bytes()
    resp = client.post(
        "/api/ingest/csv",
        files=[("files", ("chargebacks.csv", raw_cb, "text/csv"))],
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["files_processed"] == 1
    assert data["total_upserted"] == 6

    # Re-upload is idempotent
    resp2 = client.post(
        "/api/ingest/csv",
        files=[("files", ("chargebacks.csv", raw_cb, "text/csv"))],
    )
    assert resp2.status_code == 200

    # 0-byte file -> 422
    r_empty = client.post(
        "/api/ingest/csv",
        files=[("files", ("empty.csv", b"", "text/csv"))],
    )
    assert r_empty.status_code == 422

    # Missing required columns -> 422
    r_bad = client.post(
        "/api/ingest/csv",
        files=[("files", ("store_orders.csv", b"order_id,foo\nPG1,bar\n", "text/csv"))],
    )
    assert r_bad.status_code == 422


def test_reconcile_run_persists_exceptions_and_updates_status(client, db_session):
    resp = client.post("/api/reconcile/run")
    assert resp.status_code == 200
    summary = resp.json()
    assert summary["totals"]["unexplained_delta_paise"] == 0
    assert summary["total_exceptions"] == 66

    db_count = db_session.scalar(select(func.count()).select_from(ReconciliationException))
    assert db_count == 66

    # Fingerprint uniqueness
    fp_count = db_session.scalar(
        select(func.count(func.distinct(ReconciliationException.fingerprint)))
    )
    assert fp_count == 66

    # PATCH status workflow
    first_exc = db_session.scalar(select(ReconciliationException).limit(1))
    r_patch = client.patch(
        f"/api/exceptions/{first_exc.id}",
        json={"status": "acknowledged"},
    )
    assert r_patch.status_code == 200
    assert r_patch.json()["status"] == "acknowledged"


def test_pages_render_correctly(client):
    assert client.get("/exceptions").status_code == 200
    partial = client.get("/exceptions/partial?issue_type=REFUND_FAILED")
    assert partial.status_code == 200
    assert "REFUND_FAILED" in partial.text

    assert client.get("/uploads").status_code == 200
    assert client.get("/webhooks").status_code == 200

    # Order trace for known order PG100578
    detail = client.get("/orders/PG100578")
    assert detail.status_code == 200
    assert "PG100578" in detail.text
    assert "pay_wQ75QqRqp3UPEB" in detail.text
    assert "NEFT/" in detail.text
    assert "AMOUNT_MISMATCH" in detail.text

    # Unknown order -> 404
    assert client.get("/orders/PG_DOES_NOT_EXIST").status_code == 404
