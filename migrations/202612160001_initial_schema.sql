-- Controle Inteligente de Caixa: PostgreSQL schema for Supabase.
-- Additive and safe to run on an empty schema. No DROP/TRUNCATE statements.
CREATE TABLE IF NOT EXISTS agencies (
    id SERIAL PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    code TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS cash_reports (
    id SERIAL PRIMARY KEY,
    movement_date TEXT NOT NULL,
    cash DOUBLE PRECISION DEFAULT 0,
    credit DOUBLE PRECISION DEFAULT 0,
    debit DOUBLE PRECISION DEFAULT 0,
    pix DOUBLE PRECISION DEFAULT 0,
    card_total DOUBLE PRECISION DEFAULT 0,
    amount_to_deposit DOUBLE PRECISION DEFAULT 0,
    deposit_date TEXT,
    deposit_amount DOUBLE PRECISION,
    deposit_notes TEXT,
    source_image TEXT,
    raw_ocr TEXT,
    created_at TEXT NOT NULL,
    agency_name TEXT,
    agency_id INTEGER REFERENCES agencies(id),
    total_sales DOUBLE PRECISION,
    tickets_sold_count INTEGER,
    tickets_returned_count INTEGER,
    tickets_exchanged_count INTEGER,
    tickets_rescheduled_count INTEGER,
    courtesies_count INTEGER,
    other_totals_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS ticket_movements (
    id SERIAL PRIMARY KEY,
    report_id INTEGER NOT NULL REFERENCES cash_reports(id),
    ticket_number TEXT NOT NULL,
    movement_type TEXT NOT NULL,
    amount DOUBLE PRECISION,
    related_ticket_number TEXT,
    document_id INTEGER,
    observations TEXT,
    created_at TEXT
);

CREATE TABLE IF NOT EXISTS documents (
    id SERIAL PRIMARY KEY,
    report_id INTEGER REFERENCES cash_reports(id),
    filename TEXT NOT NULL,
    document_type TEXT NOT NULL,
    stored_path TEXT NOT NULL,
    created_at TEXT NOT NULL,
    original_name TEXT,
    sha256 TEXT,
    mime_type TEXT,
    status TEXT NOT NULL DEFAULT 'confirmed',
    raw_ocr TEXT,
    operation_date TEXT
);

CREATE TABLE IF NOT EXISTS document_ticket_movements (
    id SERIAL PRIMARY KEY,
    document_id INTEGER NOT NULL REFERENCES documents(id),
    ticket_number TEXT NOT NULL,
    movement_type TEXT NOT NULL,
    amount DOUBLE PRECISION,
    related_ticket_number TEXT,
    observations TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS deposits (
    id SERIAL PRIMARY KEY,
    report_id INTEGER REFERENCES cash_reports(id),
    document_id INTEGER REFERENCES documents(id),
    bank TEXT,
    deposit_date TEXT,
    deposit_time TEXT,
    amount DOUBLE PRECISION NOT NULL,
    authentication_number TEXT,
    operation_id TEXT,
    agency_account TEXT,
    cash_note_count INTEGER,
    notes TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS ocr_processings (
    id SERIAL PRIMARY KEY,
    document_id INTEGER NOT NULL REFERENCES documents(id),
    engine TEXT NOT NULL,
    raw_text TEXT NOT NULL DEFAULT '',
    extracted_json TEXT NOT NULL DEFAULT '{}',
    confidence_json TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL,
    created_at TEXT NOT NULL,
    provider TEXT,
    model TEXT,
    response_id TEXT,
    raw_output_json TEXT,
    reviewed_json TEXT,
    error_code TEXT,
    prompt_version TEXT,
    reviewed_at TEXT
);

CREATE TABLE IF NOT EXISTS audit_log (
    id SERIAL PRIMARY KEY,
    entity_type TEXT NOT NULL,
    entity_id INTEGER,
    action TEXT NOT NULL,
    details_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);

DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'ticket_movements_document_id_fkey') THEN
        ALTER TABLE ticket_movements ADD CONSTRAINT ticket_movements_document_id_fkey
            FOREIGN KEY (document_id) REFERENCES documents(id);
    END IF;
END $$;

CREATE INDEX IF NOT EXISTS idx_cash_reports_date ON cash_reports(movement_date);
CREATE INDEX IF NOT EXISTS idx_cash_reports_agency ON cash_reports(agency_id);
CREATE INDEX IF NOT EXISTS idx_tickets_number ON ticket_movements(ticket_number);
CREATE INDEX IF NOT EXISTS idx_document_tickets_number ON document_ticket_movements(ticket_number);
CREATE INDEX IF NOT EXISTS idx_documents_report ON documents(report_id);
CREATE INDEX IF NOT EXISTS idx_deposits_date ON deposits(deposit_date);
CREATE INDEX IF NOT EXISTS idx_deposits_report ON deposits(report_id);
CREATE INDEX IF NOT EXISTS idx_ocr_document ON ocr_processings(document_id);

CREATE TABLE IF NOT EXISTS schema_migrations (
    version TEXT PRIMARY KEY,
    applied_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
INSERT INTO schema_migrations(version)
VALUES ('202612160001_initial_schema')
ON CONFLICT (version) DO NOTHING;
