-- ============================================================================
-- Project 06: Split-Shipment 3-Way AP Matching & Exception Ownership Router
-- Isolated PostgreSQL Schema: proj06_ap
-- STRICT MONETARY RULE: ALL prices, totals, and variances use NUMERIC(12,2)
-- ============================================================================

CREATE SCHEMA IF NOT EXISTS proj06_ap;

-- 1. Purchase Orders (Source of Truth for Ordered Quantities & Contracted Unit Prices)
CREATE TABLE IF NOT EXISTS proj06_ap.purchase_orders (
    id              BIGSERIAL PRIMARY KEY,
    po_number       VARCHAR(64)    NOT NULL UNIQUE,
    vendor_name     VARCHAR(255)   NOT NULL,
    vendor_email    VARCHAR(255)   NOT NULL DEFAULT 'vendor-ar@local.test',
    sku             VARCHAR(64)    NOT NULL,
    description     TEXT           NOT NULL DEFAULT '',
    qty_ordered     INTEGER        NOT NULL CHECK (qty_ordered > 0),
    unit_price      NUMERIC(12,2)  NOT NULL CHECK (unit_price >= 0.00),
    total_amount    NUMERIC(12,2)  NOT NULL CHECK (total_amount >= 0.00),
    currency        VARCHAR(8)     NOT NULL DEFAULT 'USD',
    status          VARCHAR(32)    NOT NULL DEFAULT 'open',
    created_at      TIMESTAMPTZ    NOT NULL DEFAULT NOW(),
    updated_at      TIMESTAMPTZ    NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_p06_po_vendor
    ON proj06_ap.purchase_orders (vendor_name);

-- 2. Goods Receipts (Supports Multiple Split / Partial Deliveries: PO12345-a, PO12345-b)
CREATE TABLE IF NOT EXISTS proj06_ap.goods_receipts (
    id                BIGSERIAL PRIMARY KEY,
    grn_number        VARCHAR(64)    NOT NULL UNIQUE,
    base_po_number    VARCHAR(64)    NOT NULL,
    split_suffix      VARCHAR(16)    NOT NULL DEFAULT '',
    full_po_ref       VARCHAR(80)    NOT NULL,
    sku               VARCHAR(64)    NOT NULL,
    qty_received      INTEGER        NOT NULL CHECK (qty_received >= 0),
    unit_price        NUMERIC(12,2)  NOT NULL DEFAULT 0.00,
    received_amount   NUMERIC(12,2)  NOT NULL DEFAULT 0.00,
    source_channel    VARCHAR(32)    NOT NULL DEFAULT 'webhook',
    source_filename   VARCHAR(255)   NOT NULL DEFAULT '',
    minio_object_key  TEXT,
    doc_sha256        VARCHAR(64),
    received_by       VARCHAR(128)   NOT NULL DEFAULT 'receiving-dock',
    received_at       TIMESTAMPTZ    NOT NULL DEFAULT NOW(),
    metadata          JSONB          NOT NULL DEFAULT '{}'::jsonb
);

CREATE INDEX IF NOT EXISTS idx_p06_grn_base_po_sku
    ON proj06_ap.goods_receipts (base_po_number, sku);

-- 3. Vendor Invoices (Ingested via IMAP ap@local.test or /webhook/p06/invoice)
CREATE TABLE IF NOT EXISTS proj06_ap.vendor_invoices (
    id                  BIGSERIAL PRIMARY KEY,
    invoice_number      VARCHAR(64)    NOT NULL UNIQUE,
    base_po_number      VARCHAR(64)    NOT NULL,
    split_suffix        VARCHAR(16)    NOT NULL DEFAULT '',
    vendor_name         VARCHAR(255)   NOT NULL DEFAULT 'Unknown Vendor',
    vendor_email        VARCHAR(255)   NOT NULL DEFAULT 'vendor-ar@local.test',
    sku                 VARCHAR(64)    NOT NULL DEFAULT 'UNKNOWN',
    qty_invoiced        INTEGER        NOT NULL CHECK (qty_invoiced >= 0),
    unit_price          NUMERIC(12,2)  NOT NULL DEFAULT 0.00,
    total_amount        NUMERIC(12,2)  NOT NULL DEFAULT 0.00,
    currency            VARCHAR(8)     NOT NULL DEFAULT 'USD',
    source_channel      VARCHAR(32)    NOT NULL DEFAULT 'webhook',
    source_filename     VARCHAR(255)   NOT NULL DEFAULT '',
    minio_object_key    TEXT,
    payment_batch_key   TEXT,
    doc_sha256          VARCHAR(64),
    match_status        VARCHAR(32)    NOT NULL DEFAULT 'PENDING',
    payment_status      VARCHAR(32)    NOT NULL DEFAULT 'unpaid',
    price_variance      NUMERIC(12,2)  NOT NULL DEFAULT 0.00,
    total_variance      NUMERIC(12,2)  NOT NULL DEFAULT 0.00,
    qty_variance        INTEGER        NOT NULL DEFAULT 0,
    received_at         TIMESTAMPTZ    NOT NULL DEFAULT NOW(),
    matched_at          TIMESTAMPTZ,
    updated_at          TIMESTAMPTZ    NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_p06_inv_base_po
    ON proj06_ap.vendor_invoices (base_po_number);

CREATE INDEX IF NOT EXISTS idx_p06_inv_match_status
    ON proj06_ap.vendor_invoices (match_status);

-- 4. Split-Shipment Cumulative 3-Way Match Ledger (1 Row per Base PO + SKU)
CREATE TABLE IF NOT EXISTS proj06_ap.split_shipment_ledger (
    id                          BIGSERIAL PRIMARY KEY,
    base_po_number              VARCHAR(64)    NOT NULL,
    sku                         VARCHAR(64)    NOT NULL,
    qty_ordered                 INTEGER        NOT NULL DEFAULT 0,
    cumulative_qty_received     INTEGER        NOT NULL DEFAULT 0,
    qty_invoiced                INTEGER        NOT NULL DEFAULT 0,
    po_unit_price               NUMERIC(12,2)  NOT NULL DEFAULT 0.00,
    invoiced_unit_price         NUMERIC(12,2)  NOT NULL DEFAULT 0.00,
    po_total_amount             NUMERIC(12,2)  NOT NULL DEFAULT 0.00,
    cumulative_received_amount  NUMERIC(12,2)  NOT NULL DEFAULT 0.00,
    invoiced_total_amount       NUMERIC(12,2)  NOT NULL DEFAULT 0.00,
    price_variance              NUMERIC(12,2)  NOT NULL DEFAULT 0.00,
    total_variance              NUMERIC(12,2)  NOT NULL DEFAULT 0.00,
    qty_variance                INTEGER        NOT NULL DEFAULT 0,
    split_count                 INTEGER        NOT NULL DEFAULT 0,
    split_refs                  JSONB          NOT NULL DEFAULT '[]'::jsonb,
    latest_invoice_number       VARCHAR(64),
    match_status                VARCHAR(32)    NOT NULL DEFAULT 'AWAITING_INVOICE',
    updated_at                  TIMESTAMPTZ    NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_p06_ledger_po_sku UNIQUE (base_po_number, sku)
);

-- 5. Cross-Department Match Exceptions & Error Trigger Manual Review Queue
CREATE TABLE IF NOT EXISTS proj06_ap.match_exceptions (
    id                       BIGSERIAL PRIMARY KEY,
    exception_code           VARCHAR(96)    NOT NULL UNIQUE,
    exception_type           VARCHAR(48)    NOT NULL,
    owner_department         VARCHAR(32)    NOT NULL,
    base_po_number           VARCHAR(64)    NOT NULL DEFAULT '',
    invoice_number           VARCHAR(64)    NOT NULL DEFAULT '',
    sku                      VARCHAR(64)    NOT NULL DEFAULT '',
    po_unit_price            NUMERIC(12,2)  NOT NULL DEFAULT 0.00,
    invoiced_unit_price      NUMERIC(12,2)  NOT NULL DEFAULT 0.00,
    price_variance           NUMERIC(12,2)  NOT NULL DEFAULT 0.00,
    total_variance           NUMERIC(12,2)  NOT NULL DEFAULT 0.00,
    qty_ordered              INTEGER        NOT NULL DEFAULT 0,
    cumulative_qty_received  INTEGER        NOT NULL DEFAULT 0,
    qty_invoiced             INTEGER        NOT NULL DEFAULT 0,
    qty_variance             INTEGER        NOT NULL DEFAULT 0,
    dispute_pdf_minio_key    TEXT,
    vendor_email_sent        BOOLEAN        NOT NULL DEFAULT FALSE,
    status                   VARCHAR(32)    NOT NULL DEFAULT 'open',
    resolution_action        VARCHAR(48),
    resolved_by              VARCHAR(128),
    resolution_notes         TEXT,
    sla_deadline_at          TIMESTAMPTZ    NOT NULL DEFAULT (NOW() + INTERVAL '48 hours'),
    escalated_at             TIMESTAMPTZ,
    hitl_resume_url          TEXT,
    source_filename          VARCHAR(255)   NOT NULL DEFAULT '',
    error_details            TEXT           NOT NULL DEFAULT '',
    metadata                 JSONB          NOT NULL DEFAULT '{}'::jsonb,
    created_at               TIMESTAMPTZ    NOT NULL DEFAULT NOW(),
    resolved_at              TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS idx_p06_exc_dept_status
    ON proj06_ap.match_exceptions (owner_department, status);

CREATE INDEX IF NOT EXISTS idx_p06_exc_type
    ON proj06_ap.match_exceptions (exception_type);

CREATE INDEX IF NOT EXISTS idx_p06_exc_sla
    ON proj06_ap.match_exceptions (sla_deadline_at)
    WHERE status = 'open' AND escalated_at IS NULL;
