<div align="center">

# n8n Invoice 3-Way Match Automation

**Open-source accounts payable workflow that parses PDF invoices and packing slips, handles split shipments with exact decimal math, and routes exceptions to the right department.**

[![n8n](https://img.shields.io/badge/n8n-2.49.6-EA4B71?style=for-the-badge&logo=n8n&logoColor=white)](https://n8n.io/)
[![PostgreSQL](https://img.shields.io/badge/PostgreSQL-16.8-4169E1?style=for-the-badge&logo=postgresql&logoColor=white)](https://www.postgresql.org/)
[![MinIO](https://img.shields.io/badge/MinIO-S3%20Archive-C72E49?style=for-the-badge&logo=minio&logoColor=white)](https://min.io/)
[![Gotenberg](https://img.shields.io/badge/Gotenberg-8.17.3-0EA5E9?style=for-the-badge)](https://gotenberg.dev/)
[![Self-Hosted](https://img.shields.io/badge/$0%2Fmo-Self--Hosted-16A34A?style=for-the-badge)](docker-compose.yml)
[![MIT License](https://img.shields.io/badge/License-MIT-0F172A?style=for-the-badge)](LICENSE)

</div>

## The Problem It Solves

Accounts payable teams spend hours chasing warehouse clerks and buyers whenever a vendor bills in two partial deliveries or slips a unit-price increase onto an invoice. Accounting teams describe how easily exceptions stall in email threads in [r/Accounting: Who owns 3-way match issues at your org?](https://www.reddit.com/r/Accounting/comments/1rlk0tg/who_owns_3way_match_issues_at_your_org/) and [How do you handle invoice exceptions that fail 3-way match?](https://www.reddit.com/r/Accounting/comments/1vy3kbw/how_do_you_handle_invoice_exceptions_that_fail/).

This n8n suite automates deterministic 3-way matching across Purchase Orders, Goods Receipt Notes (GRNs), and Vendor Invoices without paid OCR APIs. It tracks cumulative partial receipts across split shipments, checks prices and quantities using exact PostgreSQL `NUMERIC(12,2)` arithmetic, approves exact matches automatically, routes mismatches to the responsible owner (Receiving, Procurement, or AP), and escalates unresolved exceptions after 48 hours.

## How It Works

```mermaid
flowchart TD
    A["Emailed Vendor PDF (IMAP) or Webhook / GRN Form"] --> B["Parse PDF via pdfplumber + Tesseract OCR"]
    B --> C["Archive Original Document in MinIO"]
    C --> D["Match Invoice Against PO and Cumulative Split-Shipment GRNs"]
    D -->|"Exact Match (Within Tolerance)"| E["Approve Payment Batch Automatically"]
    D -->|"Qty Mismatch or Missing GRN"| F["Route to Receiving Team"]
    D -->|"Unit Price Variance"| G["Route to Procurement Team"]
    D -->|"Missing PO"| H["Generate Gotenberg Dispute PDF and Email Vendor"]
    F & G & H --> I["48-Hour SLA Watchdog Escalates to AP Controller"]
```

- **Deterministic local PDF parsing:** Bundled `doc-parser` container extracts tables and line items via `pdfplumber` with automatic Tesseract OCR fallback for scanned PDFs at zero API cost.
- **Split-shipment cumulative ledger:** Links partial packing slips (`PO-1001-A`, `PO-1001-B`) to the base PO in PostgreSQL so partial deliveries match cleanly without false quantity alerts.
- **Role-based exception routing:** Sends quantity and missing-receipt issues to Receiving, unit-price increases to Procurement, and missing-PO invoices straight to a Gotenberg dispute PDF emailed back to the vendor.
- **Exact decimal accounting:** Stores every unit price, subtotal, tax, and variance in PostgreSQL `NUMERIC(12,2)` columns to prevent floating-point rounding drift.

## Zero-Cost Stack ($0/month)

| Component | Tool / Image | Role |
| :--- | :--- | :--- |
| Workflow Engine | `docker.n8n.io/n8nio/n8n:2.49.6` | Orchestrates ingestion, matching, approvals, and 48h SLA escalation |
| AP Ledger | `postgres:16.8-alpine` | Stores POs, cumulative GRNs, invoices, and exception ownership |
| Document Parser | `./doc-parser` (`pdfplumber` + Tesseract OCR) | Extracts structured invoice and packing slip line items locally |
| Archive & Disputes | `coollabsio/minio` + `minio/mc` + `gotenberg/gotenberg:8.17.3` | Archives source PDFs and renders formal vendor dispute notices |
| Mail & Alerts | `greenmail/standalone:2.1.15`, `axllent/mailpit:v1.33.1`, `./mock-sink` | Local AP inbox polling, vendor dispute email, and team notifications |

## Quickstart (5 Minutes on Localhost)

```bash
git clone https://github.com/ameer-agent-dev/n8n-invoice-3way-match-automation.git
cd n8n-invoice-3way-match-automation
cp .env.example .env
docker compose up -d --build
```

Open `http://localhost:5678`, create a Personal API Key (`Settings -> n8n API`), set `N8N_API_KEY` in `.env`, and import all four linked workflows:

```bash
python3 scripts/import_and_link.py
```

Bind your `Postgres`, `MinIO S3`, `IMAP`, and `SMTP` credentials in n8n, then submit a test invoice to `POST http://localhost:5678/webhook/p06/invoice`.

## Included Workflows & Client Deployment

| Workflow File | Display Name | Trigger | Purpose |
| :--- | :--- | :--- | :--- |
| [`00_parent_ap_3way_match_orchestrator.json`](workflows/00_parent_ap_3way_match_orchestrator.json) | `[Invoice 3-Way Match] 1. AP 3-Way Match Orchestrator` | IMAP / Webhooks / GRN Form | Ingests vendor invoices and warehouse packing slips |
| [`01_sub_deterministic_doc_parser.json`](workflows/01_sub_deterministic_doc_parser.json) | `[Invoice 3-Way Match] 2. PDF Invoice & PO Parser` | Sub-workflow | Extracts line items via `doc-parser` and archives PDFs in MinIO |
| [`02_sub_cumulative_3way_matcher.json`](workflows/02_sub_cumulative_3way_matcher.json) | `[Invoice 3-Way Match] 3. Cumulative Split-Shipment Matcher` | Sub-workflow | Reconciles invoices against POs and cumulative GRN quantities |
| [`03_sub_role_based_exception_router.json`](workflows/03_sub_role_based_exception_router.json) | `[Invoice 3-Way Match] 4. Exception Ownership Router` | Sub-workflow / Schedule / Webhook / Form / Error Trigger | Routes exceptions by role, emails dispute PDFs, and escalates overdue items |

To roll out for a finance team on a VPS or n8n Cloud, connect the IMAP node to `ap@company.com`, sync your ERP's open POs into the `purchase_orders` table, and route Receiving/Procurement notifications to Slack, Microsoft Teams, or email.

## Testing & License

End-to-end automated tests live in [`tests/run_tests.py`](tests/run_tests.py), with verified scenario results in [`tests/TEST_REPORT.md`](tests/TEST_REPORT.md). Released under the [MIT License](LICENSE).
