-- ============================================================================
-- Project 06: Seed Purchase Orders for End-to-End 3-Way AP Match Scenarios
-- Idempotent UPSERT — safe to re-run before every test suite execution.
-- NOTE: PO99999 is intentionally omitted to verify MISSING_PO dispute routing.
-- ============================================================================

INSERT INTO proj06_ap.purchase_orders (
    po_number, vendor_name, vendor_email, sku, description,
    qty_ordered, unit_price, total_amount, currency, status
) VALUES
(
    'PO12345',
    'Apex Industrial Supply Co.',
    'vendor-ar@local.test',
    'SKU-VALVE-100',
    'Stainless Steel Ball Valve 2-inch (Split-Shipment Exact Match Test)',
    100,
    12.50,
    1250.00,
    'USD',
    'open'
),
(
    'PO12346',
    'Precision Hydraulics Ltd.',
    'vendor-ar@local.test',
    'SKU-PUMP-200',
    'Hydraulic Gear Pump Assembly (Price Variance Test: PO $12.50 vs Inv $14.75)',
    50,
    12.50,
    625.00,
    'USD',
    'open'
),
(
    'PO12347',
    'Meridian Fasteners Inc.',
    'vendor-ar@local.test',
    'SKU-BOLT-300',
    'Grade-8 Structural Flange Bolt Kit (Qty Variance Test: GRN 50 vs Inv 80)',
    80,
    8.40,
    672.00,
    'USD',
    'open'
),
(
    'PO12348',
    'Northern Seals Corp.',
    'vendor-ar@local.test',
    'SKU-SEAL-400',
    'Viton High-Temp O-Ring Pack (Missing GRN Test)',
    25,
    19.95,
    498.75,
    'USD',
    'open'
)
ON CONFLICT (po_number) DO UPDATE SET
    vendor_name  = EXCLUDED.vendor_name,
    vendor_email = EXCLUDED.vendor_email,
    sku          = EXCLUDED.sku,
    description  = EXCLUDED.description,
    qty_ordered  = EXCLUDED.qty_ordered,
    unit_price   = EXCLUDED.unit_price,
    total_amount = EXCLUDED.total_amount,
    currency     = EXCLUDED.currency,
    status       = 'open',
    updated_at   = NOW();
