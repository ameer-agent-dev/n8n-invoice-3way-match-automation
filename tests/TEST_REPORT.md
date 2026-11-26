# n8n-invoice-3way-match-automation End-to-End Verification Report

- **Project:** `n8n-06-split-shipment-3way-ap-matcher`
- **PostgreSQL Schema:** `proj06_ap`
- **Run Timestamp (UTC):** `2026-11-26T08:25:26.300794+00:00`
- **Overall Result:** **PASS (7/7 scenarios passed)**
- **Stack Cost:** `$0/month` (n8n CE `2.49.6`, PostgreSQL `16.8`, MinIO `ap-docs`, Gotenberg `8.17.3`, `pdfplumber`/`Tesseract`, Mailpit + GreenMail IMAP)

---

## 1. Scenario Results Matrix

| ID | Scenario | Status | HTTP / Transport | Real n8n Execution IDs | Verification Evidence |
| :--- | :--- | :---: | :--- | :--- | :--- |
| `S1` | Split-Shipment Cumulative EXACT_MATCH (PO12345-a 60 + PO12345-b 40) | **PASS** | `GRN-a=200, GRN-b=200, INV=200` | `grn_a:301`, `grn_b:304`, `inv_parent:307`, `inv_parser:308`, `inv_matcher:309` | Splits=['PO12345-a', 'PO12345-b'], cumulative_qty=100/100, total=$1250.00, variance=$0.00, payment_status=approved_for_payment, MinIO batch=ap-docs/payment-batches/batch_INV-2026-1001.json (verified) |
| `S2` | Price Variance -> Procurement Routing & Approval (PO12346) | **PASS** | `GRN=200, INV=200, RESOLVE=200` | `inv_parent:317`, `router:320`, `resolve:321` | PO $12.50 vs Inv $14.75 (+$2.25/unit, +$112.50 total) routed to procurement (EXC-PRICE_VARIANCE-PO12346-INV-2026-1002-320); resolved_approved -> ledger=APPROVED_WITH_VARIANCE, MinIO batch=ap-docs/payment-batches/approved_variance_INV-2026-1002.json |
| `S3` | Quantity Variance -> Receiving Routing & Hold Payment (PO12347) | **PASS** | `GRN=200, INV=200, RESOLVE=200` | `inv_parent:325`, `router:328`, `resolve:329` | Received 50 vs Invoiced 80 (+30 qty, +$252.00) routed to receiving (EXC-QTY_VARIANCE-PO12347-INV-2026-1003-328); mock-sink alert verified; hold_payment applied in Postgres |
| `S4` | Missing PO -> Gotenberg Dispute PDF & Mailpit Vendor AR Email (PO99999) | **PASS** | `INV=200, MAILPIT=200` | `inv_parent:330`, `router:333` | owner=vendor_ar, MinIO=ap-docs/disputes/PO99999/dispute_EXC-MISSING_PO-PO99999-INV-2026-9999-333.pdf (verified), Mailpit ID=5SKL6xw3ZxZayyOw7yg5d4, PDF attachment=dispute_EXC-MISSING_PO-PO99999-INV-2026-9999-333.pdf (90299 bytes, application/pdf) |
| `S5` | Corrupted PDF -> Webhook 422 + Live IMAP Error Trigger Manual Review | **PASS** | `WEBHOOK=422, SMTP/IMAP=250` | `wh_parent:334`, `wh_parser:335`, `wh_router:336`, `err_trigger_code:EXC-ERR-337-339` | Webhook 422 queued EXC-UNPARSEABLE_PDF-NOPO-NOINV-336 (UNPARSEABLE_PDF); SMTP->IMAP corrupted PDF fired live Error Trigger -> EXC-ERR-337-339 (UNPARSEABLE_PDF_REVIEW, owner=ap_manual_review) |
| `S6` | Live SMTP -> Mailpit -> GreenMail IMAP Invoice Ingestion (ap@local.test) | **PASS** | `SMTP=250, IMAP=OK` | `imap-polled` | INV-2026-1001-IMAP ingested via source_channel=imap, match_status=EXACT_MATCH, payment_status=approved_for_payment, MinIO raw=raw-invoices/341_inv_PO12345_imap.pdf, batch=payment-batches/batch_INV-2026-1001-IMAP.json |
| `S7` | PostgreSQL NUMERIC(12,2) Penny-Exact Monetary Schema Audit | **PASS** | `SQL=OK` | `schema-audit` | Verified all 19 monetary columns across proj06_ap are strictly NUMERIC(12,2) (0 float/double columns) |

---

## 2. Live PostgreSQL `proj06_ap.split_shipment_ledger` Snapshot

| Base PO | SKU | Ordered | Cum. Recv | Invoiced | Splits | PO Price | Inv Price | Price Var | Total Var | Match Status |
| :--- | :--- | :---: | :---: | :---: | :--- | :---: | :---: | :---: | :---: | :--- |
| `PO12345` | `SKU-VALVE-100` | 100 | 100 | 100 | `['PO12345-a', 'PO12345-b']` | `$12.50` | `$12.50` | `$0.00` | `$0.00` | `EXACT_MATCH` |
| `PO12346` | `SKU-PUMP-200` | 50 | 50 | 50 | `['PO12346-a']` | `$12.50` | `$14.75` | `$2.25` | `$112.50` | `APPROVED_WITH_VARIANCE` |
| `PO12347` | `SKU-BOLT-300` | 80 | 50 | 80 | `['PO12347-a']` | `$8.40` | `$8.40` | `$0.00` | `$252.00` | `PAYMENT_HOLD` |
| `PO99999` | `SKU-MYSTERY-999` | 0 | 0 | 20 | `[]` | `$0.00` | `$45.00` | `$45.00` | `$900.00` | `MISSING_PO` |

---

## 3. Live PostgreSQL `proj06_ap.match_exceptions` Snapshot

| ID | Exception Code | Type | Owner Dept | Status | Vendor Email Sent | Dispute PDF (MinIO) |
| :---: | :--- | :--- | :--- | :--- | :---: | :--- |
| 1 | `EXC-PRICE_VARIANCE-PO12346-INV-2026-1002-320` | `PRICE_VARIANCE` | `procurement` | `resolved_approved` | `False` |: |
| 2 | `EXC-QTY_VARIANCE-PO12347-INV-2026-1003-328` | `QTY_VARIANCE` | `receiving` | `resolved_hold` | `False` |: |
| 3 | `EXC-MISSING_PO-PO99999-INV-2026-9999-333` | `MISSING_PO` | `vendor_ar` | `disputed_vendor` | `True` | `ap-docs/disputes/PO99999/dispute_EXC-MISSING_PO-PO99999-INV-2026-9999-333.pdf` |
| 4 | `EXC-UNPARSEABLE_PDF-NOPO-NOINV-336` | `UNPARSEABLE_PDF` | `ap_manual_review` | `open` | `False` |: |
| 5 | `EXC-ERR-337-339` | `UNPARSEABLE_PDF_REVIEW` | `ap_manual_review` | `open` | `False` |: |

---

