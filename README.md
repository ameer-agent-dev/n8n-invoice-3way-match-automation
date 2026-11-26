<div align="center">

# Split-Shipment 3-Way AP Matching & Cross-Department Exception Ownership Router

[![n8n Community Edition](https://img.shields.io/badge/n8n-2.49.6%20CE-EA4B71?style=for-the-badge&logo=n8n&logoColor=white)](https://n8n.io)
[![Monthly Cost](https://img.shields.io/badge/Stack%20Cost-%240%2Fmonth-10B981?style=for-the-badge)](./docker-compose.yml)
[![PostgreSQL](https://img.shields.io/badge/PostgreSQL-16.8%20NUMERIC(12%2C2)-4169E1?style=for-the-badge&logo=postgresql&logoColor=white)](./sql/schema.sql)
[![Gotenberg](https://img.shields.io/badge/Gotenberg-8.17.3%20PDF-0EA5E9?style=for-the-badge)](./docker-compose.yml)
[![MinIO](https://img.shields.io/badge/MinIO-S3%20ap--docs-C72E49?style=for-the-badge&logo=minio&logoColor=white)](./docker-compose.yml)
[![Deterministic](https://img.shields.io/badge/AI%20Dependency-0%25%20Deterministic-6366F1?style=for-the-badge)](#architecture)

**A 100% open-source, penny-exact `$0/month` Accounts Payable 3-way matching engine that accumulates split/partial shipments (`PO12345-a`, `PO12345-b`) in PostgreSQL `NUMERIC(12,2)`, routes exceptions directly to the owning department (Receiving, Procurement, or Vendor AR) with automated Gotenberg Discrepancy Dispute PDFs, and enforces 48-hour SLA escalations.**

</div>

---

## 1. Real-World Problem & Community Evidence

Small- and mid-market Accounts Payable teams repeatedly run into three structural bottlenecks reported across `r/Accounting`:

1. **Split & Partial Shipment Mismatches (`PO12345-a`, `PO12345-b`):** Vendors bill a consolidated 100-unit invoice while Warehouse Receiving logs multiple partial packing slips (`60` + `40` units), causing naive 1:1 match scripts to falsely block payment and trigger hours of manual email chasing ([r/Accounting: *"3-way match invoice doesn't align with purchase order"*](https://www.reddit.com/r/Accounting/comments/1iv5k3o/3way_match_invoice_doesnt_align_with_purchase/)).
2. **Cross-Department Blame Ping-Pong:** When a mismatch occurs, AP clerks spend days guessing whether Receiving missed a packing slip, Procurement updated a contract price, or the vendor billed an invalid PO ([r/Accounting: *"Who owns 3-way match issues at your org?"*](https://www.reddit.com/r/Accounting/comments/1rlk0tg/who_owns_3way_match_issues_at_your_org/)).
3. **Exception Triage Bottlenecks & Unreadable PDFs:** Corrupted or badly scanned vendor PDFs stall silently, and exceptions sit unresolved without clear SLA ownership ([r/Accounting: *"How do you handle invoice exceptions that fail 3-way match?"*](https://www.reddit.com/r/Accounting/comments/1vy3kbw/how_do_you_handle_invoice_exceptions_that_fail/)).

### Novelty Gap vs. Existing `n8n.io/workflows` Templates

| Existing Template | Limitation Solved by Project 06 |
| :--- | :--- |
| **`n8n.io/workflows` `#12662` & `#21074`** | Require paid Xero / OpenAI / Slack subscriptions; rely on probabilistic LLM extraction for dollar amounts instead of deterministic penny-exact math. |
| **`n8n.io/workflows` `#19446`** | Requires manual Google Sheet entry, ignores cumulative split shipments (`-a`, `-b`), and dumps every failure into a generic Finance `PAYMENT_HOLD` email instead of routing ownership to Receiving, Procurement, or Vendor AR with formal Dispute PDFs. |

---

## 2. Architecture & Workflow Topology

Project 06 is composed of **4 modular nested n8n workflows** backed by isolated PostgreSQL schema `proj06_ap` and pre-provisioned MinIO bucket `ap-docs`:

```mermaid
flowchart TD
    IMAP["GreenMail IMAP (ap@local.test)"] --> PARENT["00_parent: AP 3-Way Match Orchestrator"]
    WH_INV["POST /webhook/p06/invoice"] --> PARENT
    WH_GRN["POST /webhook/p06/grn & Form p06/grn-form"] --> PARENT

    PARENT --> SUB1["01_sub: Deterministic PDF Parser (pdfplumber + Tesseract)"]
    SUB1 --> MINIO_RAW[("MinIO ap-docs: raw-invoices/ & raw-grns/")]
    SUB1 -->|"parse_ok = true"| SUB2["02_sub: Cumulative 3-Way Matcher (Postgres NUMERIC 12,2)"]
    SUB1 -->|"HTTP 422 / Corrupted PDF (Webhook)"| SUB3["03_sub: Role-Based Exception Router & Error Trigger"]
    PARENT -.->|"Unhandled IMAP Parse Failure -> errorWorkflow"| SUB3

    SUB2 --> PG[("PostgreSQL proj06_ap: POs, GRNs, Invoices, Split Ledger")]
    SUB2 -->|"EXACT_MATCH ($0.00 variance)"| MINIO_PAY[("MinIO ap-docs: payment-batches/batch_*.json")]
    SUB2 -->|"PRICE / QTY / MISSING_GR / MISSING_PO"| SUB3

    SUB3 -->|"QTY_VARIANCE / MISSING_GR"| RECV["Receiving Dept Alert + Form/Webhook Resolve"]
    SUB3 -->|"PRICE_VARIANCE"| PROC["Procurement Dept Alert + Form/Webhook Resolve"]
    SUB3 -->|"MISSING_PO"| GOTEN["Gotenberg Chromium: Render Dispute PDF"]
    GOTEN --> MINIO_DISP[("MinIO ap-docs: disputes/PO*/dispute_*.pdf")]
    GOTEN --> SMTP["Mailpit SMTP: Email Vendor AR w/ PDF Attachment"]
    SUB3 -->|"48h SLA Breach Watchdog"| APC["AP Controller HITL Escalation (Approve / Hold)"]
    SUB3 -->|"Error Trigger"| MANUAL["proj06_ap.match_exceptions (UNPARSEABLE_PDF_REVIEW)"]
```

### Invoice & Exception Lifecycle State Machine

```mermaid
stateDiagram-v2
    [*] --> INGESTED: IMAP PDF or Webhook Upload
    INGESTED --> MANUAL_REVIEW: Corrupted PDF (422 / Error Trigger)
    INGESTED --> PARTIAL_RECEIPT: Split GRN (PO12345-a)
    PARTIAL_RECEIPT --> READY_FOR_INVOICE: Final Split GRN (PO12345-b)
    READY_FOR_INVOICE --> EXACT_MATCH: Sum(GRNs) == PO == Invoice & $0.00 Variance
    EXACT_MATCH --> APPROVED_FOR_PAYMENT: Payment Batch JSON Exported to MinIO

    INGESTED --> PRICE_VARIANCE: Inv Unit Price != PO Unit Price
    INGESTED --> QTY_VARIANCE: Inv Qty != Cumulative GRN Qty
    INGESTED --> MISSING_GR: Cumulative GRN Qty == 0
    INGESTED --> MISSING_PO: PO Not Found in Registry

    PRICE_VARIANCE --> PROCUREMENT_QUEUE: Assigned to procurement
    QTY_VARIANCE --> RECEIVING_QUEUE: Assigned to receiving
    MISSING_GR --> RECEIVING_QUEUE: Assigned to receiving
    MISSING_PO --> DISPUTED_VENDOR: Gotenberg Dispute PDF Emailed to Vendor AR

    PROCUREMENT_QUEUE --> APPROVED_WITH_VARIANCE: Procurement / AP Controller Approve
    PROCUREMENT_QUEUE --> PAYMENT_HOLD: Hold Payment
    RECEIVING_QUEUE --> RECEIPT_CONFIRMED: Receiving Confirms Goods
    RECEIVING_QUEUE --> PAYMENT_HOLD: Hold Payment
    APPROVED_WITH_VARIANCE --> APPROVED_FOR_PAYMENT: Variance Batch Exported to MinIO
```

---

## 3. Nested Workflow Inventory

| File | Workflow Name | Trigger(s) | Core Responsibility |
| :--- | :--- | :--- | :--- |
| [`workflows/00_parent_ap_3way_match_orchestrator.json`](./workflows/00_parent_ap_3way_match_orchestrator.json) | `Orchestrate Split-Shipment 3-Way AP Matching` | `emailReadImap` (`ap@local.test`), `POST /webhook/p06/invoice`, `POST /webhook/p06/grn`, Form `p06/grn-form` | Entry orchestrator chaining Sub-WFs 1–3; throws on corrupted IMAP PDFs so workflow-level `errorWorkflow` triggers Sub-WF 3 automatically. |
| [`workflows/01_sub_deterministic_doc_parser.json`](./workflows/01_sub_deterministic_doc_parser.json) | `Parse AP PDF Document Deterministically` | `executeWorkflowTrigger` (`passthrough`) | Accepts IMAP binary PDFs, webhook base64 PDFs, or structured GRNs; archives raw PDFs to MinIO `ap-docs`; parses via local `pdfplumber` + Tesseract OCR (`doc-parser:8001`). |
| [`workflows/02_sub_cumulative_3way_matcher.json`](./workflows/02_sub_cumulative_3way_matcher.json) | `Run Cumulative 3-Way AP Match in Postgres` | `executeWorkflowTrigger` (`workflowInputs`) | Persists split GRNs & invoices; computes cumulative `SUM(qty_received)` and exact `NUMERIC(12,2)` variances in SQL; exports payment-ready JSON batches to MinIO `ap-docs`. |
| [`workflows/03_sub_role_based_exception_router.json`](./workflows/03_sub_role_based_exception_router.json) | `Route AP Match Exceptions and Handle SLA HITL` | `errorTrigger`, `executeWorkflowTrigger`, `POST /webhook/p06/exception-resolve`, Form `p06/exception-form`, Hourly SLA Schedule | Routes exceptions by owning department, renders & emails Gotenberg Dispute PDFs for `MISSING_PO`, applies HITL approvals/holds, escalates 48h SLA breaches, and captures unhandled workflow errors. |

---

## 4. `$0/month` Bill of Materials (100% Open-Source Self-Hosted)

| Component | Pinned Image / Tool | Role | Monthly Cost |
| :--- | :--- | :--- | :---: |
| **Workflow Engine** | `docker.n8n.io/n8nio/n8n:2.49.6` | Orchestration, webhooks, native n8n Forms, Error Triggers | `$0` |
| **Relational Ledger** | `postgres:16.8-alpine` | Isolated `proj06_ap` schema with strict `NUMERIC(12,2)` currency math | `$0` |
| **PDF Text & OCR** | `pdfplumber 0.11.5` + `tesseract 5.3.0` (`python:3.12.9-slim-bookworm`) | Deterministic local PDF extraction with OCR fallback | `$0` |
| **Dispute PDF Engine** | `gotenberg/gotenberg:8.17.3` | Chromium HTML-to-PDF rendering for Vendor AR Dispute Notices | `$0` |
| **Object Storage** | `coollabsio/minio:RELEASE.2025-10-15T17-29-55Z` | Raw PDF archive (`ap-docs`), Dispute PDFs, payment-ready JSON batches | `$0` |
| **Email Transport** | `axllent/mailpit:v1.33.1` + `greenmail/standalone:2.1.15` | SMTP outbound Dispute PDFs + real IMAP `ap@local.test` invoice inbox | `$0` |
| **Total** | | **Zero paid SaaS, zero ERP licenses, zero LLM API tokens** | **`$0/month`** |

---

## 5. 5-Minute Quickstart

### Prerequisites
- Docker Engine + Docker Compose v2 (or shared portfolio stack `../shared-infra/docker-compose.yml` running on `n8n_shared_infra`)
- Python 3.10+ (standard library only — zero `pip install` needed!)

### Steps

1. **Copy environment template:**
   ```bash
   cp .env.example .env
   ```
2. **Initialize PostgreSQL schema & seed Purchase Orders:**
   ```bash
   psql -h localhost -U n8n_admin -d n8n_portfolio -f sql/schema.sql
   psql -h localhost -U n8n_admin -d n8n_portfolio -f sql/seed_test_data.sql
   ```
3. **Boot stack (standalone mode if not using shared portfolio infra):**
   ```bash
   docker network create n8n_shared_infra || true
   docker compose --profile standalone up -d
   ```
4. **Import & activate the 4 workflows in order:**
   Import `03_sub_role_based_exception_router.json` first (set as Error Workflow on the other 3), then `01_sub`, `02_sub`, and `00_parent` linking live sub-workflow IDs.
5. **Generate real Gotenberg fixture PDFs & run the full end-to-end test suite:**
   ```bash
   python tests/generate_fixture_pdfs.py
   python tests/run_tests.py
   ```

---

## 6. Verified End-to-End Test Matrix

Full live execution IDs, HTTP status codes, PostgreSQL ledger snapshots, Mailpit PDF attachment metadata, and MinIO object proofs are recorded in [`tests/TEST_REPORT.md`](./tests/TEST_REPORT.md).

| Scenario | Test Case | Expected Outcome |
| :---: | :--- | :--- |
| **S1** | Split shipment `PO12345-a` (60) + `PO12345-b` (40) vs 100-unit PO & invoice @ `$12.50` = `$1250.00` | `EXACT_MATCH` (`$0.00` variance), `approved_for_payment`, MinIO payment batch JSON exported |
| **S2** | Price variance `PO12346` (PO `$12.50` vs Inv `$14.75`, qty 50 -> `+$2.25/unit`, `+$112.50` total) | Routed to `procurement`; `/webhook/p06/exception-resolve` approval updates ledger & exports MinIO batch |
| **S3** | Quantity variance `PO12347` (50 received vs 80 invoiced @ `$8.40` -> `+30` qty, `+$252.00`) | Routed to `receiving`; `hold_payment` resolution persists hold status in Postgres |
| **S4** | Missing PO `PO99999` (`INV-2026-9999`, `$900.00`) | Gotenberg Dispute PDF rendered, archived to MinIO `ap-docs/disputes/PO99999/`, emailed to `vendor-ar@local.test` |
| **S5** | Corrupted/unreadable PDF (`inv_corrupted.pdf`) via Webhook AND via SMTP/IMAP | Webhook returns HTTP `422` (`manual_review_queued`); IMAP triggers live `errorTrigger` (`UNPARSEABLE_PDF_REVIEW`) |
| **S6** | Live SMTP -> Mailpit -> GreenMail IMAP (`ap@local.test`) valid invoice PDF | Ingested with `source_channel='imap'`, achieves `EXACT_MATCH` and exports payment batch |
| **S7** | PostgreSQL schema precision audit (`information_schema.columns`) | 100% of monetary columns verified as `NUMERIC(12,2)` (zero floats) |

---

## 7. Security & Financial Integrity Checklist

- [x] **Penny-Exact Arithmetic:** Every price, total, and variance column in `proj06_ap` uses `NUMERIC(12,2)` (never `FLOAT`/`DOUBLE PRECISION`), and all 3-way match math executes natively in PostgreSQL SQL.
- [x] **Parameterized SQL Only:** Every PostgreSQL query across all workflows uses positional parameters (`$1, $2, ...`) — zero string-interpolated SQL.
- [x] **Zero Hardcoded Secrets:** All database, SMTP, IMAP, and MinIO credentials use n8n's encrypted credential store; `.gitignore` excludes `.env`, `.shared.env`, keys, and dumps.
- [x] **Pinned Container Tags:** Zero `:latest` tags anywhere in `docker-compose.yml`.
- [x] **No Paid ERP Lock-In:** Approved invoices export as vendor-neutral standard JSON payment batches to MinIO `ap-docs/payment-batches/` ready for any ERP or ACH bank import.
