#!/usr/bin/env python3
"""
Generate realistic searchable AP PDF fixtures (split GRNs, vendor invoices,
price/quantity variance invoices, missing-PO invoice, and a corrupted PDF)
using self-hosted Gotenberg (http://localhost:3000/forms/chromium/convert/html).

100% Python standard library — zero third-party packages required.
"""

from __future__ import annotations

import os
import pathlib
import sys
import urllib.error
import urllib.request
import uuid

GOTENBERG_URL = os.environ.get("GOTENBERG_URL", "http://localhost:3000").rstrip("/")
FIXTURES_DIR = pathlib.Path(__file__).resolve().parent / "fixtures"


def _render_html_to_pdf(html: str) -> bytes:
    """POST index.html as multipart/form-data to Gotenberg Chromium endpoint."""
    boundary = f"----P06GotenbergBoundary{uuid.uuid4().hex}"
    parts = [
        f"--{boundary}\r\n".encode("utf-8"),
        b'Content-Disposition: form-data; name="files"; filename="index.html"\r\n',
        b"Content-Type: text/html; charset=utf-8\r\n\r\n",
        html.encode("utf-8"),
        b"\r\n",
        f"--{boundary}--\r\n".encode("utf-8"),
    ]
    body = b"".join(parts)
    req = urllib.request.Request(
        f"{GOTENBERG_URL}/forms/chromium/convert/html",
        data=body,
        method="POST",
        headers={
            "Content-Type": f"multipart/form-data; boundary={boundary}",
            "Content-Length": str(len(body)),
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            pdf_bytes = resp.read()
    except urllib.error.URLError as exc:
        raise RuntimeError(
            f"Gotenberg PDF render failed at {GOTENBERG_URL}: {exc}"
        ) from exc

    if not pdf_bytes.startswith(b"%PDF-"):
        raise RuntimeError("Gotenberg did not return valid PDF bytes")
    return pdf_bytes


def _build_document_html(
    *,
    doc_title: str,
    doc_badge: str,
    doc_number_label: str,
    doc_number: str,
    po_ref: str,
    vendor_name: str,
    vendor_email: str,
    sku: str,
    item_description: str,
    qty_label: str,
    quantity: int,
    unit_price: str,
    total_amount: str,
    issue_date: str = "2026-11-26",
    notes: str = "",
) -> str:
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<style>
  body {{ font-family: Arial, Helvetica, sans-serif; color: #0f172a; margin: 36px; line-height: 1.55; }}
  .header {{ border-bottom: 3px solid #1d4ed8; padding-bottom: 12px; margin-bottom: 20px; }}
  .badge {{ display: inline-block; background: #dbeafe; color: #1e40af; font-weight: bold; padding: 4px 10px; border-radius: 4px; font-size: 12px; }}
  h1 {{ margin: 8px 0 4px 0; font-size: 24px; }}
  .field {{ margin: 4px 0; font-size: 14px; }}
  .box {{ background: #f8fafc; border: 1px solid #cbd5e1; border-radius: 6px; padding: 16px; margin: 16px 0; }}
  .total {{ font-size: 18px; font-weight: bold; color: #0f172a; margin-top: 12px; }}
  .footer {{ margin-top: 28px; font-size: 11px; color: #64748b; border-top: 1px solid #e2e8f0; padding-top: 10px; }}
</style>
</head>
<body>
  <div class="header">
    <span class="badge">{doc_badge}</span>
    <h1>{doc_title}</h1>
    <div class="field">Document Date: {issue_date}</div>
  </div>

  <div class="box">
    <div class="field">{doc_number_label}: {doc_number}</div>
    <div class="field">PO Number: {po_ref}</div>
    <div class="field">Vendor Name: {vendor_name}</div>
    <div class="field">Vendor Email: {vendor_email}</div>
  </div>

  <div class="box">
    <div class="field">SKU: {sku}</div>
    <div class="field">Item Description: {item_description}</div>
    <div class="field">{qty_label}: {quantity}</div>
    <div class="field">Unit Price: ${unit_price}</div>
    <div class="total">Total Amount: ${total_amount}</div>
  </div>

  <p>{notes}</p>
  <div class="footer">Deterministic Test Fixture — Project 06 Split-Shipment 3-Way AP Matching Engine</div>
</body>
</html>
"""


FIXTURE_SPECS: list[tuple[str, dict[str, object]]] = [
    (
        "grn_PO12345_a.pdf",
        {
            "doc_title": "GOODS RECEIPT / PACKING SLIP",
            "doc_badge": "RECEIVING DOCK — SPLIT SHIPMENT A",
            "doc_number_label": "GRN Number",
            "doc_number": "GRN-PO12345-A",
            "po_ref": "PO12345-a",
            "vendor_name": "Apex Industrial Supply Co.",
            "vendor_email": "vendor-ar@local.test",
            "sku": "SKU-VALVE-100",
            "item_description": "Stainless Steel Ball Valve 2-inch (Partial Shipment 1 of 2)",
            "qty_label": "Quantity Received",
            "quantity": 60,
            "unit_price": "12.50",
            "total_amount": "750.00",
            "notes": "Dock 4 inspection passed. Remaining 40 units backordered under PO12345-b.",
        },
    ),
    (
        "grn_PO12345_b.pdf",
        {
            "doc_title": "GOODS RECEIPT / PACKING SLIP",
            "doc_badge": "RECEIVING DOCK — SPLIT SHIPMENT B",
            "doc_number_label": "GRN Number",
            "doc_number": "GRN-PO12345-B",
            "po_ref": "PO12345-b",
            "vendor_name": "Apex Industrial Supply Co.",
            "vendor_email": "vendor-ar@local.test",
            "sku": "SKU-VALVE-100",
            "item_description": "Stainless Steel Ball Valve 2-inch (Partial Shipment 2 of 2)",
            "qty_label": "Quantity Received",
            "quantity": 40,
            "unit_price": "12.50",
            "total_amount": "500.00",
            "notes": "Final split shipment received. Cumulative quantity now equals 100 ordered units.",
        },
    ),
    (
        "inv_PO12345_exact.pdf",
        {
            "doc_title": "VENDOR INVOICE",
            "doc_badge": "ACCOUNTS RECEIVABLE — FULL PO BILLING",
            "doc_number_label": "Invoice Number",
            "doc_number": "INV-2026-1001",
            "po_ref": "PO12345",
            "vendor_name": "Apex Industrial Supply Co.",
            "vendor_email": "vendor-ar@local.test",
            "sku": "SKU-VALVE-100",
            "item_description": "Stainless Steel Ball Valve 2-inch (Combined Billing for Splits -a & -b)",
            "qty_label": "Quantity Invoiced",
            "quantity": 100,
            "unit_price": "12.50",
            "total_amount": "1250.00",
            "notes": "Net 30 terms. Consolidated invoice covering split deliveries PO12345-a (60) and PO12345-b (40).",
        },
    ),
    (
        "inv_PO12345_imap.pdf",
        {
            "doc_title": "VENDOR INVOICE",
            "doc_badge": "ACCOUNTS RECEIVABLE — IMAP DELIVERY",
            "doc_number_label": "Invoice Number",
            "doc_number": "INV-2026-1001-IMAP",
            "po_ref": "PO12345",
            "vendor_name": "Apex Industrial Supply Co.",
            "vendor_email": "vendor-ar@local.test",
            "sku": "SKU-VALVE-100",
            "item_description": "Stainless Steel Ball Valve 2-inch (Emailed Invoice Verification)",
            "qty_label": "Quantity Invoiced",
            "quantity": 100,
            "unit_price": "12.50",
            "total_amount": "1250.00",
            "notes": "Delivered via SMTP/IMAP to ap@local.test for automated mailbox ingestion.",
        },
    ),
    (
        "grn_PO12346_full.pdf",
        {
            "doc_title": "GOODS RECEIPT / PACKING SLIP",
            "doc_badge": "RECEIVING DOCK — FULL RECEIPT",
            "doc_number_label": "GRN Number",
            "doc_number": "GRN-PO12346-A",
            "po_ref": "PO12346-a",
            "vendor_name": "Precision Hydraulics Ltd.",
            "vendor_email": "vendor-ar@local.test",
            "sku": "SKU-PUMP-200",
            "item_description": "Hydraulic Gear Pump Assembly",
            "qty_label": "Quantity Received",
            "quantity": 50,
            "unit_price": "12.50",
            "total_amount": "625.00",
            "notes": "All 50 assemblies received intact at Dock 2.",
        },
    ),
    (
        "inv_PO12346_price_var.pdf",
        {
            "doc_title": "VENDOR INVOICE",
            "doc_badge": "ACCOUNTS RECEIVABLE — PRICE VARIANCE TEST",
            "doc_number_label": "Invoice Number",
            "doc_number": "INV-2026-1002",
            "po_ref": "PO12346",
            "vendor_name": "Precision Hydraulics Ltd.",
            "vendor_email": "vendor-ar@local.test",
            "sku": "SKU-PUMP-200",
            "item_description": "Hydraulic Gear Pump Assembly (Invoiced at $14.75 vs PO $12.50)",
            "qty_label": "Quantity Invoiced",
            "quantity": 50,
            "unit_price": "14.75",
            "total_amount": "737.50",
            "notes": "Includes unapproved $2.25/unit raw-material surcharge (+$112.50 total variance).",
        },
    ),
    (
        "grn_PO12347_partial.pdf",
        {
            "doc_title": "GOODS RECEIPT / PACKING SLIP",
            "doc_badge": "RECEIVING DOCK — PARTIAL RECEIPT",
            "doc_number_label": "GRN Number",
            "doc_number": "GRN-PO12347-A",
            "po_ref": "PO12347-a",
            "vendor_name": "Meridian Fasteners Inc.",
            "vendor_email": "vendor-ar@local.test",
            "sku": "SKU-BOLT-300",
            "item_description": "Grade-8 Structural Flange Bolt Kit (50 of 80 Received)",
            "qty_label": "Quantity Received",
            "quantity": 50,
            "unit_price": "8.40",
            "total_amount": "420.00",
            "notes": "Short shipment: only 50 kits arrived on Pallet #1; 30 kits missing.",
        },
    ),
    (
        "inv_PO12347_qty_var.pdf",
        {
            "doc_title": "VENDOR INVOICE",
            "doc_badge": "ACCOUNTS RECEIVABLE — QUANTITY VARIANCE TEST",
            "doc_number_label": "Invoice Number",
            "doc_number": "INV-2026-1003",
            "po_ref": "PO12347",
            "vendor_name": "Meridian Fasteners Inc.",
            "vendor_email": "vendor-ar@local.test",
            "sku": "SKU-BOLT-300",
            "item_description": "Grade-8 Structural Flange Bolt Kit (Billed 80 vs 50 Received)",
            "qty_label": "Quantity Invoiced",
            "quantity": 80,
            "unit_price": "8.40",
            "total_amount": "672.00",
            "notes": "Vendor billed full 80-unit order prior to delivery of remaining 30 units.",
        },
    ),
    (
        "inv_PO99999_missing_po.pdf",
        {
            "doc_title": "VENDOR INVOICE",
            "doc_badge": "ACCOUNTS RECEIVABLE — MISSING PO TEST",
            "doc_number_label": "Invoice Number",
            "doc_number": "INV-2026-9999",
            "po_ref": "PO99999",
            "vendor_name": "Phantom Supplies LLC",
            "vendor_email": "vendor-ar@local.test",
            "sku": "SKU-MYSTERY-999",
            "item_description": "Unordered Emergency Retrofit Kit (No Matching PO)",
            "qty_label": "Quantity Invoiced",
            "quantity": 20,
            "unit_price": "45.00",
            "total_amount": "900.00",
            "notes": "References non-existent PO99999 — should trigger Gotenberg Dispute PDF emailed to Vendor AR.",
        },
    ),
]


def generate_all(output_dir: pathlib.Path = FIXTURES_DIR) -> dict[str, pathlib.Path]:
    output_dir.mkdir(parents=True, exist_ok=True)
    generated: dict[str, pathlib.Path] = {}

    for filename, spec in FIXTURE_SPECS:
        html = _build_document_html(**spec)  # type: ignore[arg-type]
        pdf_bytes = _render_html_to_pdf(html)
        out_path = output_dir / filename
        out_path.write_bytes(pdf_bytes)
        generated[filename] = out_path
        print(f"[OK] Generated {out_path.name} ({len(pdf_bytes):,} bytes)")

    # Corrupted / truncated PDF bytes to trigger doc-parser HTTP 422 & Error Trigger review queue
    corrupted_path = output_dir / "inv_corrupted.pdf"
    corrupted_bytes = (
        b"%PDF-1.4\n"
        b"%\xe2\xe3\xcf\xd3\n"
        b"1 0 obj << /Type /Catalog /Pages 999 0 R >> endobj\n"
        b"CORRUPTED_TRUNCATED_STREAM_WITHOUT_XREF_OR_EOF_MARKER_0000FFFF"
    )
    corrupted_path.write_bytes(corrupted_bytes)
    generated["inv_corrupted.pdf"] = corrupted_path
    print(f"[OK] Generated {corrupted_path.name} ({len(corrupted_bytes):,} bytes, intentionally invalid)")

    return generated


if __name__ == "__main__":
    try:
        files = generate_all()
        print(f"\nSuccessfully generated {len(files)} fixture PDFs in {FIXTURES_DIR}")
    except Exception as err:
        print(f"[ERROR] {err}", file=sys.stderr)
        sys.exit(1)
