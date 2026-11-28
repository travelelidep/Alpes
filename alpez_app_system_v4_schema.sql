-- ============================================================================
-- ALPEZ APP v4 - ESQUEMA DE BASE DE DATOS OPERATIVA E INTEGRACIÓN SISTEMA NOB
-- Consumo Masivo Venezuela · Precios Escalonados Alpez · Cajas, Pagos Vzla & Despacho
-- ============================================================================

CREATE TABLE IF NOT EXISTS exchange_rates (
    id SERIAL PRIMARY KEY,
    currency_pair VARCHAR(10) NOT NULL DEFAULT 'USD/VES',
    rate DECIMAL(18, 4) NOT NULL,
    source VARCHAR(50) DEFAULT 'NOB_SYNC',
    effective_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS stores (
    store_id VARCHAR(30) PRIMARY KEY,
    store_name VARCHAR(120) NOT NULL,
    city VARCHAR(80) NOT NULL DEFAULT 'Maracaibo',
    nob_branch_code VARCHAR(40) UNIQUE NOT NULL,
    active BOOLEAN DEFAULT TRUE
);

CREATE TABLE IF NOT EXISTS pos_registers (
    register_id VARCHAR(40) PRIMARY KEY,
    store_id VARCHAR(30) REFERENCES stores(store_id),
    register_name VARCHAR(80) NOT NULL,
    cashier_name VARCHAR(120) NOT NULL,
    status VARCHAR(20) NOT NULL DEFAULT 'OPEN', -- OPEN, CLOSED, LOCKED_BY_SECURITY
    opening_float_usd DECIMAL(12, 2) NOT NULL DEFAULT 0.00,
    opening_float_ves DECIMAL(18, 2) NOT NULL DEFAULT 0.00,
    expected_usd DECIMAL(12, 2) NOT NULL DEFAULT 0.00,
    expected_ves DECIMAL(18, 2) NOT NULL DEFAULT 0.00,
    last_heartbeat TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS dispatch_staff (
    staff_id VARCHAR(40) PRIMARY KEY,
    full_name VARCHAR(120) NOT NULL,
    role VARCHAR(40) NOT NULL, -- JEFE_ALMACEN, DESPACHADOR, CHOFER
    phone_whatsapp VARCHAR(30) NOT NULL,
    assigned_vehicle VARCHAR(60),
    active BOOLEAN DEFAULT TRUE
);

CREATE TABLE IF NOT EXISTS zones_routes (
    route_id VARCHAR(30) PRIMARY KEY,
    zone_name VARCHAR(100) NOT NULL,
    city VARCHAR(80) NOT NULL DEFAULT 'Maracaibo',
    vendor_id VARCHAR(40),
    vendor_name VARCHAR(100),
    dispatcher_id VARCHAR(40) REFERENCES dispatch_staff(staff_id),
    driver_id VARCHAR(40) REFERENCES dispatch_staff(staff_id),
    min_order_usd DECIMAL(10, 2) NOT NULL DEFAULT 80.00,
    target_truck_load_kg DECIMAL(10, 2) DEFAULT 1500.00,
    delivery_days VARCHAR(50) DEFAULT 'LUN-MIE-VIE',
    active BOOLEAN DEFAULT TRUE
);

CREATE TABLE IF NOT EXISTS products (
    sku VARCHAR(50) PRIMARY KEY,
    nob_item_code VARCHAR(50) UNIQUE NOT NULL,
    name VARCHAR(200) NOT NULL,
    category VARCHAR(80) NOT NULL,
    warehouse_aisle VARCHAR(30) DEFAULT 'PASILLO-A1',
    unit_type VARCHAR(30) NOT NULL,
    units_per_bulk INT NOT NULL DEFAULT 1,
    weight_kg DECIMAL(10, 3) NOT NULL DEFAULT 1.000,
    cost_usd DECIMAL(12, 4) NOT NULL,
    price_retail_usd DECIMAL(12, 4) NOT NULL,
    price_wholesale_usd DECIMAL(12, 4) NOT NULL, -- Precio tramo mayorista Alpez
    price_vip_bulk_usd DECIMAL(12, 4) NOT NULL,  -- Precio tramo VIP volumen Alpez
    min_wholesale_qty INT NOT NULL DEFAULT 5,
    min_vip_qty INT NOT NULL DEFAULT 15,
    stock_available INT NOT NULL DEFAULT 0,
    stock_reserved INT NOT NULL DEFAULT 0,
    reorder_point INT NOT NULL DEFAULT 50,
    safety_stock INT NOT NULL DEFAULT 20,
    is_featured_today BOOLEAN DEFAULT FALSE,
    is_published BOOLEAN DEFAULT TRUE,
    last_price_update TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS customers (
    customer_id VARCHAR(40) PRIMARY KEY,
    nob_client_code VARCHAR(50) UNIQUE,
    business_name VARCHAR(150) NOT NULL,
    customer_type VARCHAR(30) NOT NULL,
    phone VARCHAR(30) NOT NULL,
    address_detail TEXT NOT NULL,
    gps_coords VARCHAR(60),
    route_id VARCHAR(30) REFERENCES zones_routes(route_id),
    credit_limit_usd DECIMAL(12, 2) DEFAULT 0.00,
    current_debt_usd DECIMAL(12, 2) DEFAULT 0.00,
    payment_blocked BOOLEAN DEFAULT FALSE
);

CREATE TABLE IF NOT EXISTS orders (
    order_id VARCHAR(50) PRIMARY KEY,
    idempotency_key VARCHAR(80) UNIQUE NOT NULL,
    nob_doc_number VARCHAR(50),
    dispatch_manifest_id VARCHAR(50),
    customer_id VARCHAR(40) REFERENCES customers(customer_id),
    route_id VARCHAR(30) REFERENCES zones_routes(route_id),
    channel VARCHAR(30) NOT NULL,
    vendor_id VARCHAR(40),
    status VARCHAR(30) NOT NULL DEFAULT 'DRAFT',
    subtotal_usd DECIMAL(12, 2) NOT NULL,
    total_ves DECIMAL(18, 2) NOT NULL,
    exchange_rate DECIMAL(18, 4) NOT NULL,
    total_weight_kg DECIMAL(10, 2) NOT NULL DEFAULT 0.00,
    payment_method VARCHAR(40) NOT NULL,
    admin_notes TEXT,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS order_items (
    id SERIAL PRIMARY KEY,
    order_id VARCHAR(50) REFERENCES orders(order_id) ON DELETE CASCADE,
    sku VARCHAR(50) REFERENCES products(sku),
    qty INT NOT NULL,
    picked_qty INT NOT NULL DEFAULT 0,
    tier_applied VARCHAR(20) NOT NULL, -- RETAIL, ALPEZ_MAYOR, ALPEZ_VIP
    unit_price_usd DECIMAL(12, 4) NOT NULL,
    unit_cost_usd DECIMAL(12, 4) NOT NULL,
    line_total_usd DECIMAL(12, 2) NOT NULL
);

CREATE TABLE IF NOT EXISTS purchase_orders_alpez (
    po_id VARCHAR(50) PRIMARY KEY,
    nob_po_number VARCHAR(50),
    supplier_name VARCHAR(150) NOT NULL,
    status VARCHAR(30) NOT NULL DEFAULT 'PROPOSED_BY_AGENT',
    total_cost_usd DECIMAL(12, 2) NOT NULL,
    created_by_agent VARCHAR(50) DEFAULT 'AGENT_COMPRAS_ALPEZ',
    approved_by VARCHAR(50),
    created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS immutable_cash_ledger (
    entry_id BIGSERIAL PRIMARY KEY,
    tx_uuid VARCHAR(60) UNIQUE NOT NULL,
    store_id VARCHAR(30) REFERENCES stores(store_id),
    register_id VARCHAR(40) REFERENCES pos_registers(register_id),
    nob_doc_number VARCHAR(50),
    direction VARCHAR(10) NOT NULL, -- IN | OUT
    payment_method VARCHAR(40) NOT NULL,
    bank_code VARCHAR(10),
    bank_reference VARCHAR(60),
    amount_usd DECIMAL(12, 2) NOT NULL,
    amount_ves DECIMAL(18, 2) NOT NULL,
    exchange_rate DECIMAL(18, 4) NOT NULL,
    prev_hash VARCHAR(64) NOT NULL,
    record_hash VARCHAR(64) NOT NULL,
    verified_by_auditor BOOLEAN DEFAULT FALSE,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS company_bank_accounts (
    account_id VARCHAR(40) PRIMARY KEY,
    bank_code VARCHAR(10) NOT NULL,
    bank_name VARCHAR(80) NOT NULL,
    account_type VARCHAR(40) NOT NULL,
    account_number_or_id VARCHAR(60) NOT NULL,
    rif_or_ci VARCHAR(30) NOT NULL,
    phone_pago_movil VARCHAR(25),
    holder_name VARCHAR(120) NOT NULL,
    daily_limit_usd DECIMAL(14, 2) NOT NULL DEFAULT 25000.00,
    daily_accumulated_usd DECIMAL(14, 2) NOT NULL DEFAULT 0.00,
    priority_order INT NOT NULL DEFAULT 1,
    active BOOLEAN DEFAULT TRUE
);

CREATE TABLE IF NOT EXISTS dispatch_manifests (
    manifest_id VARCHAR(50) PRIMARY KEY,
    nob_guia_despacho VARCHAR(50),
    route_id VARCHAR(30) REFERENCES zones_routes(route_id),
    dispatcher_id VARCHAR(40) REFERENCES dispatch_staff(staff_id),
    driver_id VARCHAR(40) REFERENCES dispatch_staff(staff_id),
    vehicle_plate VARCHAR(25),
    total_orders INT NOT NULL DEFAULT 0,
    total_weight_kg DECIMAL(10, 2) NOT NULL DEFAULT 0.00,
    total_value_usd DECIMAL(12, 2) NOT NULL DEFAULT 0.00,
    status VARCHAR(30) NOT NULL DEFAULT 'PENDING_PICKING',
    notified_whatsapp BOOLEAN DEFAULT FALSE,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP,
    dispatched_at TIMESTAMP WITH TIME ZONE
);

CREATE TABLE IF NOT EXISTS agent_audit_logs (
    log_id BIGSERIAL PRIMARY KEY,
    agent_name VARCHAR(60) NOT NULL,
    action_type VARCHAR(60) NOT NULL,
    entity_type VARCHAR(40) NOT NULL,
    entity_id VARCHAR(60) NOT NULL,
    rule_triggered VARCHAR(120) NOT NULL,
    payload_before JSONB,
    payload_after JSONB,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
);
