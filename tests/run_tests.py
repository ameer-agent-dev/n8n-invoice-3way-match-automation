#!/usr/bin/env python3
"""
End-to-End Test Suite for Project 06:
Split-Shipment 3-Way AP Matching & Cross-Department Exception Ownership Router

100% Python standard library (zero third-party pip packages required).
Verifies:
  1. Split-shipment cumulative EXACT_MATCH (PO12345-a 60 + PO12345-b 40 vs 100 PO & Invoice @ $12.50 = $1250.00)
     + MinIO payment-ready batch export + exact NUMERIC(12,2) cent arithmetic
  2. Price variance (PO12346: $12.50 vs $14.75 -> +$2.25/unit, +$112.50 total) -> Procurement routing
     + /webhook/p06/exception-resolve approval updating Postgres ledger & exporting variance-approved batch
  3. Quantity variance (PO12347: 50 received vs 80 invoiced -> +30 qty, +$252.00) -> Receiving routing
     + /webhook/p06/exception-resolve hold_payment
  4. Missing PO (PO99999) -> Gotenberg Discrepancy Dispute PDF -> MinIO archive -> Mailpit SMTP email
     with verified PDF attachment to vendor-ar@local.test
  5. Corrupted / unreadable PDF -> HTTP 422 manual_review_queued via webhook AND real SMTP->IMAP
     delivery triggering live n8n Error Trigger (UNPARSEABLE_PDF_REVIEW in proj06_ap.match_exceptions)
  6. Live SMTP -> Mailpit -> GreenMail IMAP (ap@local.test) valid vendor invoice ingestion
  7. PostgreSQL schema audit verifying 100% NUMERIC(12,2) monetary types (zero FLOAT/REAL columns)

Automatically writes tests/TEST_REPORT.md with real execution IDs, HTTP codes, and Postgres proof.
"""

from __future__ import annotations

import base64
import datetime as dt
import email.message
import json
import os
import pathlib
import smtplib
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

# Ensure local tests/ directory is importable for generate_fixture_pdfs
TESTS_DIR = pathlib.Path(__file__).resolve().parent
REPO_DIR = TESTS_DIR.parent
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))

import generate_fixture_pdfs  # noqa: E402

N8N_BASE = os.environ.get("N8N_BASE_URL", "http://localhost:5678").rstrip("/")
MAILPIT_API = os.environ.get("MAILPIT_API_URL", "http://localhost:8025").rstrip("/")
SMTP_HOST = os.environ.get("SMTP_HOST", "127.0.0.1")
SMTP_PORT = int(os.environ.get("SMTP_PORT", "1025"))
MOCK_SINK_API = os.environ.get("MOCK_SINK_URL", "http://localhost:8091").rstrip("/")
SCHEMA = "proj06_ap"


def _http_json(
    method: str,
    url: str,
    payload: dict[str, Any] | None = None,
    timeout: int = 45,
) -> tuple[int, Any]:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            try:
                return resp.status, json.loads(raw) if raw else {}
            except json.JSONDecodeError:
                return resp.status, raw
    except urllib.error.HTTPError as err:
        raw = err.read().decode("utf-8", errors="replace")
        try:
            return err.code, json.loads(raw) if raw else {}
        except json.JSONDecodeError:
            return err.code, raw


def _psql(sql: str, db: str = "n8n_portfolio", tuples_only: bool = True) -> str:
    """Run SQL against shared-postgres via WSL2 docker exec (zero Windows psycopg2 needed)."""
    flags = ["-U", "n8n_admin", "-d", db, "-v", "ON_ERROR_STOP=1"]
    if tuples_only:
        flags.extend(["-t", "-A"])
    cmd = ["wsl", "-d", "Ubuntu", "--", "docker", "exec", "-i", "shared-postgres", "psql", *flags]
    proc = subprocess.run(cmd, input=sql, text=True, capture_output=True, check=False)
    if proc.returncode != 0:
        raise RuntimeError(f"psql failed ({proc.returncode}): {proc.stderr.strip()}")
    return proc.stdout.strip()


def _psql_json(sql: str, db: str = "n8n_portfolio") -> list[dict[str, Any]]:
    wrapped = f"SELECT COALESCE(json_agg(t), '[]'::json)::text FROM ({sql}) t;"
    out = _psql(wrapped, db=db, tuples_only=True)
    if not out:
        return []
    return json.loads(out)


def _minio_object_exists(bucket: str, key: str) -> tuple[bool, int]:
    """Verify object exists inside shared-minio container data directory or via mc stat."""
    safe_path = f"/data/{bucket}/{key}".replace("..", "")
    cmd = [
        "wsl",
        "-d",
        "Ubuntu",
        "--",
        "docker",
        "exec",
        "shared-minio",
        "sh",
        "-c",
        f"test -e '{safe_path}' && stat -c '%s' '{safe_path}' || ls -la '/data/{bucket}/{os.path.dirname(key)}' 2>/dev/null | head -n 5",
    ]
    proc = subprocess.run(cmd, text=True, capture_output=True, check=False)
    out = proc.stdout.strip()
    if proc.returncode == 0 and out.isdigit():
        return True, int(out)
    # MinIO stores objects as directories containing xl.meta; check via mc stat if mc exists or test -d
    cmd2 = [
        "wsl",
        "-d",
        "Ubuntu",
        "--",
        "docker",
        "exec",
        "shared-minio",
        "sh",
        "-c",
        f"test -e '/data/{bucket}/{key}' && echo FOUND || echo MISSING",
    ]
    proc2 = subprocess.run(cmd2, text=True, capture_output=True, check=False)
    return ("FOUND" in proc2.stdout), 0


def _send_smtp_pdf(
    to_addr: str,
    from_addr: str,
    subject: str,
    body_text: str,
    pdf_path: pathlib.Path,
) -> None:
    msg = email.message.EmailMessage()
    msg["From"] = from_addr
    msg["To"] = to_addr
    msg["Subject"] = subject
    msg.set_content(body_text)
    msg.add_attachment(
        pdf_path.read_bytes(),
        maintype="application",
        subtype="pdf",
        filename=pdf_path.name,
    )
    with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=15) as smtp:
        smtp.send_message(msg)


def _read_pdf_b64(path: pathlib.Path) -> str:
    return base64.b64encode(path.read_bytes()).decode("ascii")


def _get_sink_p06_messages() -> list[dict[str, Any]]:
    status, data = _http_json("GET", f"{MOCK_SINK_API}/messages?channel=p06&limit=200")
    if status != 200 or not isinstance(data, dict):
        return []
    return data.get("messages", [])


def _find_mailpit_message(subject_contains: str, to_contains: str = "vendor-ar@local.test") -> dict[str, Any] | None:
    status, listing = _http_json("GET", f"{MAILPIT_API}/api/v1/messages?limit=50")
    if status != 200 or not isinstance(listing, dict):
        return None
    for m in listing.get("messages", []):
        subj = str(m.get("Subject", ""))
        tos = [str(r.get("Address", "")) for r in m.get("To", [])]
        if subject_contains in subj and any(to_contains in t for t in tos):
            msg_id = m.get("ID")
            st2, detail = _http_json("GET", f"{MAILPIT_API}/api/v1/message/{msg_id}")
            if st2 == 200 and isinstance(detail, dict):
                return detail
    return None


def _get_recent_n8n_executions(since_iso: str) -> list[dict[str, Any]]:
    sql = f"""
    SELECT e.id::text AS execution_id,
           e."workflowId" AS workflow_id,
           w.name AS workflow_name,
           e.status,
           e.mode,
           e."startedAt"
    FROM execution_entity e
    JOIN workflow_entity w ON w.id = e."workflowId"
    WHERE (w.name LIKE '%AP%' OR w.name LIKE '%3-Way%' OR w.name LIKE '%Exception%')
      AND e."startedAt" >= '{since_iso}'::timestamptz
    ORDER BY e.id DESC
    LIMIT 40
    """
    try:
        return _psql_json(sql, db="n8n_app")
    except Exception:
        return []


def reset_database() -> None:
    schema_sql = (REPO_DIR / "sql" / "schema.sql").read_text(encoding="utf-8")
    seed_sql = (REPO_DIR / "sql" / "seed_test_data.sql").read_text(encoding="utf-8")
    _psql(schema_sql)
    _psql(
        f"TRUNCATE {SCHEMA}.goods_receipts, {SCHEMA}.vendor_invoices, "
        f"{SCHEMA}.split_shipment_ledger, {SCHEMA}.match_exceptions RESTART IDENTITY;"
    )
    _psql(seed_sql)
    print("[OK] Reset proj06_ap schema and seeded 4 Purchase Orders (PO12345..PO12348; PO99999 intentionally absent)")


def run_all() -> int:
    run_started = dt.datetime.now(dt.timezone.utc)
    run_started_iso = run_started.isoformat()
    run_tag = run_started.strftime("%Y%m%d%H%M%S")
    results: list[dict[str, Any]] = []

    print("=== Project 06 End-to-End Test Suite ===")
    fixtures = generate_fixture_pdfs.generate_all()
    reset_database()

    # -------------------------------------------------------------------------
    # Scenario 1: Split-Shipment Cumulative EXACT_MATCH (PO12345-a 60 + PO12345-b 40 vs 100 PO & Invoice)
    # -------------------------------------------------------------------------
    print("\n--- Scenario 1: Split-Shipment Cumulative EXACT_MATCH (PO12345-a + PO12345-b) ---")
    try:
        st_a, res_a = _http_json(
            "POST",
            f"{N8N_BASE}/webhook/p06/grn",
            {"filename": "grn_PO12345_a.pdf", "pdf_base64": _read_pdf_b64(fixtures["grn_PO12345_a.pdf"])},
        )
        assert st_a == 200, f"GRN-a expected 200, got {st_a}: {res_a}"
        assert res_a.get("cumulative_qty_received") == 60, f"GRN-a expected cum qty 60, got {res_a}"
        assert res_a.get("split_count") == 1, f"GRN-a expected split_count 1, got {res_a}"

        st_b, res_b = _http_json(
            "POST",
            f"{N8N_BASE}/webhook/p06/grn",
            {"filename": "grn_PO12345_b.pdf", "pdf_base64": _read_pdf_b64(fixtures["grn_PO12345_b.pdf"])},
        )
        assert st_b == 200, f"GRN-b expected 200, got {st_b}: {res_b}"
        assert res_b.get("cumulative_qty_received") == 100, f"GRN-b expected cum qty 100, got {res_b}"
        assert res_b.get("split_count") == 2, f"GRN-b expected split_count 2, got {res_b}"
        assert res_b.get("split_refs") == ["PO12345-a", "PO12345-b"], f"Unexpected split_refs: {res_b}"

        st_inv, res_inv = _http_json(
            "POST",
            f"{N8N_BASE}/webhook/p06/invoice",
            {"filename": "inv_PO12345_exact.pdf", "pdf_base64": _read_pdf_b64(fixtures["inv_PO12345_exact.pdf"])},
        )
        assert st_inv == 200, f"Invoice expected 200, got {st_inv}: {res_inv}"
        assert res_inv.get("match_status") == "EXACT_MATCH", f"Expected EXACT_MATCH, got {res_inv}"
        assert res_inv.get("payment_status") == "approved_for_payment", f"Expected approved_for_payment, got {res_inv}"
        assert res_inv.get("price_variance") == "0.00", f"Expected 0.00 price_variance, got {res_inv}"
        assert res_inv.get("total_variance") == "0.00", f"Expected 0.00 total_variance, got {res_inv}"

        # Verify Postgres exact NUMERIC(12,2) state
        inv_rows = _psql_json(
            f"SELECT invoice_number, match_status, payment_status, "
            f"to_char(unit_price,'FM999999990.00') AS unit_price, "
            f"to_char(total_amount,'FM999999990.00') AS total_amount, "
            f"to_char(price_variance,'FM999999990.00') AS price_variance, "
            f"to_char(total_variance,'FM999999990.00') AS total_variance, "
            f"payment_batch_key, minio_object_key "
            f"FROM {SCHEMA}.vendor_invoices WHERE invoice_number = 'INV-2026-1001'"
        )
        assert len(inv_rows) == 1 and inv_rows[0]["match_status"] == "EXACT_MATCH", f"DB invoice mismatch: {inv_rows}"
        assert inv_rows[0]["total_amount"] == "1250.00" and inv_rows[0]["total_variance"] == "0.00"

        led_rows = _psql_json(
            f"SELECT base_po_number, qty_ordered, cumulative_qty_received, qty_invoiced, split_count, split_refs, match_status "
            f"FROM {SCHEMA}.split_shipment_ledger WHERE base_po_number = 'PO12345'"
        )
        assert len(led_rows) == 1 and led_rows[0]["cumulative_qty_received"] == 100 and led_rows[0]["split_count"] == 2

        batch_key = inv_rows[0]["payment_batch_key"]
        batch_exists, _ = _minio_object_exists("ap-docs", batch_key)
        assert batch_exists, f"Expected MinIO payment batch object ap-docs/{batch_key} to exist"

        results.append({
            "id": "S1",
            "name": "Split-Shipment Cumulative EXACT_MATCH (PO12345-a 60 + PO12345-b 40)",
            "passed": True,
            "http_codes": f"GRN-a={st_a}, GRN-b={st_b}, INV={st_inv}",
            "execution_ids": [
                f"grn_a:{res_a.get('parent_execution_id')}",
                f"grn_b:{res_b.get('parent_execution_id')}",
                f"inv_parent:{res_inv.get('parent_execution_id')}",
                f"inv_parser:{res_inv.get('parser_execution_id')}",
                f"inv_matcher:{res_inv.get('matcher_execution_id')}",
            ],
            "evidence": (
                f"Splits={led_rows[0]['split_refs']}, cumulative_qty=100/100, "
                f"total=$1250.00, variance=$0.00, payment_status=approved_for_payment, "
                f"MinIO batch=ap-docs/{batch_key} (verified)"
            ),
        })
        print("[PASS] Scenario 1 passed")
    except Exception as exc:
        results.append({
            "id": "S1",
            "name": "Split-Shipment Cumulative EXACT_MATCH (PO12345-a 60 + PO12345-b 40)",
            "passed": False,
            "http_codes": "ERR",
            "execution_ids": [],
            "evidence": str(exc),
        })
        print(f"[FAIL] Scenario 1 failed: {exc}")

    # -------------------------------------------------------------------------
    # Scenario 2: Price Variance (PO12346) -> Procurement Routing -> Resolution & Ledger Update
    # -------------------------------------------------------------------------
    print("\n--- Scenario 2: Price Variance -> Procurement Routing & Resolution (PO12346) ---")
    try:
        st_grn, res_grn = _http_json(
            "POST",
            f"{N8N_BASE}/webhook/p06/grn",
            {"filename": "grn_PO12346_full.pdf", "pdf_base64": _read_pdf_b64(fixtures["grn_PO12346_full.pdf"])},
        )
        assert st_grn == 200 and res_grn.get("cumulative_qty_received") == 50

        st_inv, res_inv = _http_json(
            "POST",
            f"{N8N_BASE}/webhook/p06/invoice",
            {"filename": "inv_PO12346_price_var.pdf", "pdf_base64": _read_pdf_b64(fixtures["inv_PO12346_price_var.pdf"])},
        )
        assert st_inv == 200, f"Price var expected 200, got {st_inv}: {res_inv}"
        assert res_inv.get("match_status") == "PRICE_VARIANCE", f"Expected PRICE_VARIANCE: {res_inv}"
        assert res_inv.get("owner_department") == "procurement", f"Expected procurement owner: {res_inv}"
        assert res_inv.get("price_variance") == "2.25", f"Expected price_variance 2.25: {res_inv}"
        assert res_inv.get("total_variance") == "112.50", f"Expected total_variance 112.50: {res_inv}"

        exc_id = res_inv["exception_id"]
        exc_code = res_inv["exception_code"]

        # Verify mock-sink received procurement routing alert
        sink_msgs = _get_sink_p06_messages()
        proc_alert = [
            m for m in sink_msgs
            if isinstance(m.get("body"), dict)
            and m["body"].get("exception_code") == exc_code
            and m["body"].get("owner_department") == "procurement"
        ]
        assert len(proc_alert) >= 1, f"Expected mock-sink alert for procurement exception {exc_code}"

        # Resolve via /webhook/p06/exception-resolve (Procurement approves variance)
        st_res, res_res = _http_json(
            "POST",
            f"{N8N_BASE}/webhook/p06/exception-resolve",
            {
                "exception_id": exc_id,
                "role": "procurement",
                "action": "approve_variance",
                "actor": "procurement-director",
                "notes": f"Approved $2.25/unit raw-material surcharge (run {run_tag})",
            },
        )
        assert st_res == 200, f"Resolve expected 200, got {st_res}: {res_res}"
        assert res_res.get("exception_status") == "resolved_approved", f"Unexpected resolve response: {res_res}"
        assert res_res.get("invoice_match_status") == "APPROVED_WITH_VARIANCE"
        assert res_res.get("payment_status") == "approved_for_payment"
        assert res_res.get("ledger_match_status") == "APPROVED_WITH_VARIANCE"

        # Verify Postgres ledger and exception transitions
        db_exc = _psql_json(
            f"SELECT id, exception_code, owner_department, status, resolution_action, resolved_by, "
            f"to_char(price_variance,'FM999999990.00') AS pv, to_char(total_variance,'FM999999990.00') AS tv "
            f"FROM {SCHEMA}.match_exceptions WHERE id = {int(exc_id)}"
        )
        assert len(db_exc) == 1 and db_exc[0]["status"] == "resolved_approved" and db_exc[0]["pv"] == "2.25" and db_exc[0]["tv"] == "112.50"

        var_batch_key = res_res.get("payment_batch_key", "")
        var_batch_exists, _ = _minio_object_exists("ap-docs", var_batch_key)
        assert var_batch_exists, f"Expected variance-approved MinIO batch ap-docs/{var_batch_key}"

        results.append({
            "id": "S2",
            "name": "Price Variance -> Procurement Routing & Approval (PO12346)",
            "passed": True,
            "http_codes": f"GRN={st_grn}, INV={st_inv}, RESOLVE={st_res}",
            "execution_ids": [
                f"inv_parent:{res_inv.get('parent_execution_id')}",
                f"router:{res_inv.get('router_execution_id')}",
                f"resolve:{res_res.get('execution_id')}",
            ],
            "evidence": (
                f"PO $12.50 vs Inv $14.75 (+$2.25/unit, +$112.50 total) routed to procurement ({exc_code}); "
                f"resolved_approved -> ledger=APPROVED_WITH_VARIANCE, MinIO batch=ap-docs/{var_batch_key}"
            ),
        })
        print("[PASS] Scenario 2 passed")
    except Exception as exc:
        results.append({
            "id": "S2",
            "name": "Price Variance -> Procurement Routing & Approval (PO12346)",
            "passed": False,
            "http_codes": "ERR",
            "execution_ids": [],
            "evidence": str(exc),
        })
        print(f"[FAIL] Scenario 2 failed: {exc}")

    # -------------------------------------------------------------------------
    # Scenario 3: Quantity Variance (PO12347: 50 GRN vs 80 Invoiced) -> Receiving Routing -> Hold Payment
    # -------------------------------------------------------------------------
    print("\n--- Scenario 3: Quantity Variance -> Receiving Routing (PO12347) ---")
    try:
        st_grn, res_grn = _http_json(
            "POST",
            f"{N8N_BASE}/webhook/p06/grn",
            {"filename": "grn_PO12347_partial.pdf", "pdf_base64": _read_pdf_b64(fixtures["grn_PO12347_partial.pdf"])},
        )
        assert st_grn == 200 and res_grn.get("cumulative_qty_received") == 50

        st_inv, res_inv = _http_json(
            "POST",
            f"{N8N_BASE}/webhook/p06/invoice",
            {"filename": "inv_PO12347_qty_var.pdf", "pdf_base64": _read_pdf_b64(fixtures["inv_PO12347_qty_var.pdf"])},
        )
        assert st_inv == 200, f"Qty var expected 200, got {st_inv}: {res_inv}"
        assert res_inv.get("match_status") == "QTY_VARIANCE", f"Expected QTY_VARIANCE: {res_inv}"
        assert res_inv.get("owner_department") == "receiving", f"Expected receiving owner: {res_inv}"
        assert res_inv.get("qty_variance") == 30, f"Expected qty_variance 30: {res_inv}"
        assert res_inv.get("total_variance") == "252.00", f"Expected total_variance 252.00: {res_inv}"

        exc_id = res_inv["exception_id"]
        exc_code = res_inv["exception_code"]

        sink_msgs = _get_sink_p06_messages()
        rec_alert = [
            m for m in sink_msgs
            if isinstance(m.get("body"), dict)
            and m["body"].get("exception_code") == exc_code
            and m["body"].get("owner_department") == "receiving"
        ]
        assert len(rec_alert) >= 1, f"Expected mock-sink alert for receiving exception {exc_code}"

        st_res, res_res = _http_json(
            "POST",
            f"{N8N_BASE}/webhook/p06/exception-resolve",
            {
                "exception_id": exc_id,
                "role": "receiving",
                "action": "hold_payment",
                "actor": "receiving-supervisor",
                "notes": "Confirmed only 50 of 80 kits arrived; hold payment pending shortage credit",
            },
        )
        assert st_res == 200 and res_res.get("exception_status") == "resolved_hold"
        assert res_res.get("payment_status") == "hold_payment"

        results.append({
            "id": "S3",
            "name": "Quantity Variance -> Receiving Routing & Hold Payment (PO12347)",
            "passed": True,
            "http_codes": f"GRN={st_grn}, INV={st_inv}, RESOLVE={st_res}",
            "execution_ids": [
                f"inv_parent:{res_inv.get('parent_execution_id')}",
                f"router:{res_inv.get('router_execution_id')}",
                f"resolve:{res_res.get('execution_id')}",
            ],
            "evidence": (
                f"Received 50 vs Invoiced 80 (+30 qty, +$252.00) routed to receiving ({exc_code}); "
                f"mock-sink alert verified; hold_payment applied in Postgres"
            ),
        })
        print("[PASS] Scenario 3 passed")
    except Exception as exc:
        results.append({
            "id": "S3",
            "name": "Quantity Variance -> Receiving Routing & Hold Payment (PO12347)",
            "passed": False,
            "http_codes": "ERR",
            "execution_ids": [],
            "evidence": str(exc),
        })
        print(f"[FAIL] Scenario 3 failed: {exc}")

    # -------------------------------------------------------------------------
    # Scenario 4: Missing PO (PO99999) -> Gotenberg Dispute PDF -> MinIO -> Mailpit Email Attachment
    # -------------------------------------------------------------------------
    print("\n--- Scenario 4: Missing PO -> Gotenberg Dispute PDF + Mailpit Email (PO99999) ---")
    try:
        st_inv, res_inv = _http_json(
            "POST",
            f"{N8N_BASE}/webhook/p06/invoice",
            {"filename": "inv_PO99999_missing_po.pdf", "pdf_base64": _read_pdf_b64(fixtures["inv_PO99999_missing_po.pdf"])},
        )
        assert st_inv == 200, f"Missing PO expected 200, got {st_inv}: {res_inv}"
        assert res_inv.get("match_status") == "MISSING_PO", f"Expected MISSING_PO: {res_inv}"
        assert res_inv.get("owner_department") == "vendor_ar", f"Expected vendor_ar owner: {res_inv}"
        assert res_inv.get("vendor_email_sent") is True, f"Expected vendor_email_sent=true: {res_inv}"

        dispute_key = res_inv.get("dispute_pdf_minio_key") or ""
        assert dispute_key.startswith("disputes/PO99999/"), f"Unexpected dispute_pdf_minio_key: {dispute_key}"
        dispute_exists, _ = _minio_object_exists("ap-docs", dispute_key)
        assert dispute_exists, f"Expected Gotenberg Dispute PDF in MinIO ap-docs/{dispute_key}"

        # Verify email with PDF attachment arrived in Mailpit
        mail_detail = None
        for _ in range(10):
            mail_detail = _find_mailpit_message("PO99999", "vendor-ar@local.test")
            if mail_detail:
                break
            time.sleep(1)
        assert mail_detail is not None, "Dispute email to vendor-ar@local.test not found in Mailpit"
        attachments = mail_detail.get("Attachments") or []
        pdf_atts = [
            a for a in attachments
            if str(a.get("FileName", "")).lower().endswith(".pdf") and int(a.get("Size", 0)) > 1000
        ]
        assert len(pdf_atts) >= 1, f"Expected non-empty PDF attachment in Mailpit message, got: {attachments}"

        results.append({
            "id": "S4",
            "name": "Missing PO -> Gotenberg Dispute PDF & Mailpit Vendor AR Email (PO99999)",
            "passed": True,
            "http_codes": f"INV={st_inv}, MAILPIT=200",
            "execution_ids": [
                f"inv_parent:{res_inv.get('parent_execution_id')}",
                f"router:{res_inv.get('router_execution_id')}",
            ],
            "evidence": (
                f"owner=vendor_ar, MinIO=ap-docs/{dispute_key} (verified), "
                f"Mailpit ID={mail_detail.get('ID')}, PDF attachment={pdf_atts[0].get('FileName')} "
                f"({pdf_atts[0].get('Size')} bytes, {pdf_atts[0].get('ContentType')})"
            ),
        })
        print("[PASS] Scenario 4 passed")
    except Exception as exc:
        results.append({
            "id": "S4",
            "name": "Missing PO -> Gotenberg Dispute PDF & Mailpit Vendor AR Email (PO99999)",
            "passed": False,
            "http_codes": "ERR",
            "execution_ids": [],
            "evidence": str(exc),
        })
        print(f"[FAIL] Scenario 4 failed: {exc}")

    # -------------------------------------------------------------------------
    # Scenario 5: Corrupted PDF -> HTTP 422 Manual Review Queue + Real IMAP Error Trigger
    # -------------------------------------------------------------------------
    print("\n--- Scenario 5: Corrupted PDF -> Webhook 422 + Real IMAP Error Trigger ---")
    try:
        # 5a: Synchronous webhook path -> HTTP 422 + UNPARSEABLE_PDF in match_exceptions
        st_bad, res_bad = _http_json(
            "POST",
            f"{N8N_BASE}/webhook/p06/invoice",
            {"filename": "inv_corrupted.pdf", "pdf_base64": _read_pdf_b64(fixtures["inv_corrupted.pdf"])},
        )
        assert st_bad == 422, f"Corrupted PDF expected HTTP 422, got {st_bad}: {res_bad}"
        assert res_bad.get("status") == "manual_review_queued", f"Unexpected 422 body: {res_bad}"
        assert res_bad.get("owner_department") == "ap_manual_review"
        exc_id_5a = res_bad.get("exception_id")

        db_5a = _psql_json(
            f"SELECT id, exception_code, exception_type, owner_department, status, source_filename "
            f"FROM {SCHEMA}.match_exceptions WHERE id = {int(exc_id_5a)}"
        )
        assert len(db_5a) == 1 and db_5a[0]["exception_type"] == "UNPARSEABLE_PDF"

        # 5b: Real SMTP -> Mailpit -> GreenMail IMAP (ap@local.test) with corrupted PDF -> triggers Error Trigger!
        _send_smtp_pdf(
            to_addr="ap@local.test",
            from_addr="broken-scanner@local.test",
            subject=f"Corrupted Vendor Invoice PDF {run_tag}",
            body_text="Automated test: corrupted attachment should fire n8n Error Trigger -> UNPARSEABLE_PDF_REVIEW.",
            pdf_path=fixtures["inv_corrupted.pdf"],
        )

        err_rows: list[dict[str, Any]] = []
        for _ in range(30):
            err_rows = _psql_json(
                f"SELECT id, exception_code, exception_type, owner_department, status, source_filename, error_details "
                f"FROM {SCHEMA}.match_exceptions WHERE exception_type = 'UNPARSEABLE_PDF_REVIEW' "
                f"ORDER BY id DESC LIMIT 1"
            )
            if err_rows:
                break
            time.sleep(1.5)

        assert len(err_rows) == 1, "Timed out waiting for IMAP Error Trigger UNPARSEABLE_PDF_REVIEW row in match_exceptions"

        results.append({
            "id": "S5",
            "name": "Corrupted PDF -> Webhook 422 + Live IMAP Error Trigger Manual Review",
            "passed": True,
            "http_codes": f"WEBHOOK={st_bad}, SMTP/IMAP=250",
            "execution_ids": [
                f"wh_parent:{res_bad.get('parent_execution_id')}",
                f"wh_parser:{res_bad.get('parser_execution_id')}",
                f"wh_router:{res_bad.get('router_execution_id')}",
                f"err_trigger_code:{err_rows[0]['exception_code']}",
            ],
            "evidence": (
                f"Webhook 422 queued {db_5a[0]['exception_code']} (UNPARSEABLE_PDF); "
                f"SMTP->IMAP corrupted PDF fired live Error Trigger -> {err_rows[0]['exception_code']} "
                f"(UNPARSEABLE_PDF_REVIEW, owner=ap_manual_review)"
            ),
        })
        print("[PASS] Scenario 5 passed")
    except Exception as exc:
        results.append({
            "id": "S5",
            "name": "Corrupted PDF -> Webhook 422 + Live IMAP Error Trigger Manual Review",
            "passed": False,
            "http_codes": "ERR",
            "execution_ids": [],
            "evidence": str(exc),
        })
        print(f"[FAIL] Scenario 5 failed: {exc}")

    # -------------------------------------------------------------------------
    # Scenario 6: Live SMTP -> Mailpit -> GreenMail IMAP Valid Invoice Ingestion (ap@local.test)
    # -------------------------------------------------------------------------
    print("\n--- Scenario 6: Live SMTP -> Mailpit -> GreenMail IMAP Valid Invoice (ap@local.test) ---")
    try:
        _send_smtp_pdf(
            to_addr="ap@local.test",
            from_addr="vendor-ar@local.test",
            subject=f"Vendor Invoice INV-2026-1001-IMAP for PO12345 ({run_tag})",
            body_text="Please process attached PDF invoice for PO12345.",
            pdf_path=fixtures["inv_PO12345_imap.pdf"],
        )

        imap_rows: list[dict[str, Any]] = []
        for _ in range(30):
            imap_rows = _psql_json(
                f"SELECT invoice_number, source_channel, match_status, payment_status, payment_batch_key, minio_object_key "
                f"FROM {SCHEMA}.vendor_invoices WHERE invoice_number = 'INV-2026-1001-IMAP'"
            )
            if imap_rows and imap_rows[0]["match_status"] == "EXACT_MATCH":
                break
            time.sleep(1.5)

        assert len(imap_rows) == 1 and imap_rows[0]["match_status"] == "EXACT_MATCH", (
            f"IMAP invoice did not complete EXACT_MATCH: {imap_rows}"
        )
        assert imap_rows[0]["source_channel"] == "imap", f"Expected source_channel=imap: {imap_rows}"

        results.append({
            "id": "S6",
            "name": "Live SMTP -> Mailpit -> GreenMail IMAP Invoice Ingestion (ap@local.test)",
            "passed": True,
            "http_codes": "SMTP=250, IMAP=OK",
            "execution_ids": ["imap-polled"],
            "evidence": (
                f"INV-2026-1001-IMAP ingested via source_channel=imap, "
                f"match_status=EXACT_MATCH, payment_status={imap_rows[0]['payment_status']}, "
                f"MinIO raw={imap_rows[0]['minio_object_key']}, batch={imap_rows[0]['payment_batch_key']}"
            ),
        })
        print("[PASS] Scenario 6 passed")
    except Exception as exc:
        results.append({
            "id": "S6",
            "name": "Live SMTP -> Mailpit -> GreenMail IMAP Invoice Ingestion (ap@local.test)",
            "passed": False,
            "http_codes": "ERR",
            "execution_ids": [],
            "evidence": str(exc),
        })
        print(f"[FAIL] Scenario 6 failed: {exc}")

    # -------------------------------------------------------------------------
    # Scenario 7: Exact Monetary Column Audit (100% NUMERIC(12,2), Zero Floats)
    # -------------------------------------------------------------------------
    print("\n--- Scenario 7: PostgreSQL NUMERIC(12,2) Monetary Precision Audit ---")
    try:
        cols = _psql_json(
            f"SELECT table_name, column_name, data_type, numeric_precision, numeric_scale "
            f"FROM information_schema.columns "
            f"WHERE table_schema = '{SCHEMA}' "
            f"AND (column_name LIKE '%price%' OR column_name LIKE '%amount%' OR column_name LIKE '%variance%') "
            f"AND column_name <> 'qty_variance' "
            f"ORDER BY table_name, column_name"
        )
        assert len(cols) >= 15, f"Expected >=15 monetary columns in {SCHEMA}, found {len(cols)}"
        bad_cols = [
            c for c in cols
            if c["data_type"] != "numeric" or c["numeric_precision"] != 12 or c["numeric_scale"] != 2
        ]
        assert not bad_cols, f"Found non-NUMERIC(12,2) monetary columns: {bad_cols}"

        results.append({
            "id": "S7",
            "name": "PostgreSQL NUMERIC(12,2) Penny-Exact Monetary Schema Audit",
            "passed": True,
            "http_codes": "SQL=OK",
            "execution_ids": ["schema-audit"],
            "evidence": f"Verified all {len(cols)} monetary columns across {SCHEMA} are strictly NUMERIC(12,2) (0 float/double columns)",
        })
        print(f"[PASS] Scenario 7 passed ({len(cols)} NUMERIC(12,2) columns verified)")
    except Exception as exc:
        results.append({
            "id": "S7",
            "name": "PostgreSQL NUMERIC(12,2) Penny-Exact Monetary Schema Audit",
            "passed": False,
            "http_codes": "ERR",
            "execution_ids": [],
            "evidence": str(exc),
        })
        print(f"[FAIL] Scenario 7 failed: {exc}")

    # Capture live n8n executions & Postgres summary snapshots
    recent_execs = _get_recent_n8n_executions(run_started_iso)
    ledger_snapshot = _psql_json(
        f"SELECT base_po_number, sku, qty_ordered, cumulative_qty_received, qty_invoiced, "
        f"split_count, split_refs, to_char(po_unit_price,'FM999999990.00') AS po_price, "
        f"to_char(invoiced_unit_price,'FM999999990.00') AS inv_price, "
        f"to_char(price_variance,'FM999999990.00') AS price_var, "
        f"to_char(total_variance,'FM999999990.00') AS total_var, match_status "
        f"FROM {SCHEMA}.split_shipment_ledger ORDER BY base_po_number"
    )
    exc_snapshot = _psql_json(
        f"SELECT id, exception_code, exception_type, owner_department, status, "
        f"vendor_email_sent, COALESCE(dispute_pdf_minio_key,'') AS dispute_pdf "
        f"FROM {SCHEMA}.match_exceptions ORDER BY id"
    )

    passed_count = sum(1 for r in results if r["passed"])
    total_count = len(results)
    report_path = TESTS_DIR / "TEST_REPORT.md"
    _write_report(
        report_path=report_path,
        run_started=run_started,
        results=results,
        passed_count=passed_count,
        total_count=total_count,
        recent_execs=recent_execs,
        ledger_snapshot=ledger_snapshot,
        exc_snapshot=exc_snapshot,
    )
    print(f"\n=== Summary: {passed_count}/{total_count} scenarios passed -> {report_path} ===")
    return 0 if passed_count == total_count else 1


def _write_report(
    *,
    report_path: pathlib.Path,
    run_started: dt.datetime,
    results: list[dict[str, Any]],
    passed_count: int,
    total_count: int,
    recent_execs: list[dict[str, Any]],
    ledger_snapshot: list[dict[str, Any]],
    exc_snapshot: list[dict[str, Any]],
) -> None:
    status_badge = "PASS" if passed_count == total_count else "FAIL"
    lines = [
        "# Project 06 End-to-End Verification Report",
        "",
        f"- **Project:** `n8n-06-split-shipment-3way-ap-matcher`",
        f"- **PostgreSQL Schema:** `proj06_ap`",
        f"- **Run Timestamp (UTC):** `{run_started.isoformat()}`",
        f"- **Overall Result:** **{status_badge} ({passed_count}/{total_count} scenarios passed)**",
        f"- **Stack Cost:** `$0/month` (n8n CE `2.49.6`, PostgreSQL `16.8`, MinIO `ap-docs`, Gotenberg `8.17.3`, `pdfplumber`/`Tesseract`, Mailpit + GreenMail IMAP)",
        "",
        "---",
        "",
        "## 1. Scenario Results Matrix",
        "",
        "| ID | Scenario | Status | HTTP / Transport | Real n8n Execution IDs | Verification Evidence |",
        "| :--- | :--- | :---: | :--- | :--- | :--- |",
    ]
    for r in results:
        st = "PASS" if r["passed"] else "FAIL"
        ex = ", ".join(f"`{e}`" for e in r["execution_ids"]) if r["execution_ids"] else "—"
        ev = str(r["evidence"]).replace("|", "\\|")
        lines.append(f"| `{r['id']}` | {r['name']} | **{st}** | `{r['http_codes']}` | {ex} | {ev} |")

    lines.extend([
        "",
        "---",
        "",
        "## 2. Live PostgreSQL `proj06_ap.split_shipment_ledger` Snapshot",
        "",
        "| Base PO | SKU | Ordered | Cum. Recv | Invoiced | Splits | PO Price | Inv Price | Price Var | Total Var | Match Status |",
        "| :--- | :--- | :---: | :---: | :---: | :--- | :---: | :---: | :---: | :---: | :--- |",
    ])
    for row in ledger_snapshot:
        lines.append(
            f"| `{row['base_po_number']}` | `{row['sku']}` | {row['qty_ordered']} | "
            f"{row['cumulative_qty_received']} | {row['qty_invoiced']} | `{row['split_refs']}` | "
            f"`${row['po_price']}` | `${row['inv_price']}` | `${row['price_var']}` | "
            f"`${row['total_var']}` | `{row['match_status']}` |"
        )

    lines.extend([
        "",
        "---",
        "",
        "## 3. Live PostgreSQL `proj06_ap.match_exceptions` Snapshot",
        "",
        "| ID | Exception Code | Type | Owner Dept | Status | Vendor Email Sent | Dispute PDF (MinIO) |",
        "| :---: | :--- | :--- | :--- | :--- | :---: | :--- |",
    ])
    for row in exc_snapshot:
        pdf_val = f"`ap-docs/{row['dispute_pdf']}`" if row["dispute_pdf"] else "—"
        lines.append(
            f"| {row['id']} | `{row['exception_code']}` | `{row['exception_type']}` | "
            f"`{row['owner_department']}` | `{row['status']}` | `{row['vendor_email_sent']}` | {pdf_val} |"
        )

    lines.extend([
        "",
        "---",
        "",
        "## 4. Captured Live n8n Execution Log (`n8n_app.execution_entity`)",
        "",
        "| Execution ID | Workflow ID | Workflow Name | Mode | Status | Started At |",
        "| :---: | :--- | :--- | :---: | :---: | :--- |",
    ])
    for ex in recent_execs[:25]:
        lines.append(
            f"| `{ex['execution_id']}` | `{ex['workflow_id']}` | {ex['workflow_name']} | "
            f"`{ex['mode']}` | `{ex['status']}` | `{ex['startedAt']}` |"
        )

    report_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


if __name__ == "__main__":
    sys.exit(run_all())
