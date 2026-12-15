"""SQLite storage and additive migrations for Controle Inteligente de Caixa."""
from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

BASE = Path(__file__).resolve().parent
DB_PATH = BASE / "controle_caixa.db"


def connect() -> sqlite3.Connection:
    con = sqlite3.connect(DB_PATH, timeout=15)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    con.execute("PRAGMA busy_timeout = 15000")
    return con


@contextmanager
def database() -> Iterator[sqlite3.Connection]:
    con = connect()
    try:
        yield con
        con.commit()
    except Exception:
        con.rollback()
        raise
    finally:
        con.close()


def _add_columns(con: sqlite3.Connection, table: str, columns: dict[str, str]) -> None:
    existing = {row[1] for row in con.execute(f'PRAGMA table_info("{table}")')}
    for name, declaration in columns.items():
        if name not in existing:
            con.execute(f'ALTER TABLE "{table}" ADD COLUMN "{name}" {declaration}')


def init_db() -> None:
    """Create new tables and add columns without dropping or rewriting old data."""
    with database() as con:
        con.executescript("""
        CREATE TABLE IF NOT EXISTS cash_reports (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            movement_date TEXT NOT NULL,
            cash REAL DEFAULT 0,
            credit REAL DEFAULT 0,
            debit REAL DEFAULT 0,
            pix REAL DEFAULT 0,
            card_total REAL DEFAULT 0,
            amount_to_deposit REAL DEFAULT 0,
            deposit_date TEXT,
            deposit_amount REAL,
            deposit_notes TEXT,
            source_image TEXT,
            raw_ocr TEXT,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS ticket_movements (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            report_id INTEGER NOT NULL,
            ticket_number TEXT NOT NULL,
            movement_type TEXT NOT NULL,
            FOREIGN KEY(report_id) REFERENCES cash_reports(id)
        );
        CREATE TABLE IF NOT EXISTS documents (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            report_id INTEGER,
            filename TEXT NOT NULL,
            document_type TEXT NOT NULL,
            stored_path TEXT NOT NULL,
            created_at TEXT NOT NULL,
            FOREIGN KEY(report_id) REFERENCES cash_reports(id)
        );
        CREATE TABLE IF NOT EXISTS document_ticket_movements (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            document_id INTEGER NOT NULL,
            ticket_number TEXT NOT NULL,
            movement_type TEXT NOT NULL,
            amount REAL,
            related_ticket_number TEXT,
            observations TEXT,
            created_at TEXT NOT NULL,
            FOREIGN KEY(document_id) REFERENCES documents(id)
        );
        CREATE TABLE IF NOT EXISTS agencies (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL UNIQUE,
            code TEXT,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS deposits (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            report_id INTEGER,
            document_id INTEGER,
            bank TEXT,
            deposit_date TEXT,
            deposit_time TEXT,
            amount REAL NOT NULL,
            authentication_number TEXT,
            operation_id TEXT,
            agency_account TEXT,
            cash_note_count INTEGER,
            notes TEXT,
            created_at TEXT NOT NULL,
            FOREIGN KEY(report_id) REFERENCES cash_reports(id),
            FOREIGN KEY(document_id) REFERENCES documents(id)
        );
        CREATE TABLE IF NOT EXISTS ocr_processings (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            document_id INTEGER NOT NULL,
            engine TEXT NOT NULL,
            raw_text TEXT NOT NULL DEFAULT '',
            extracted_json TEXT NOT NULL DEFAULT '{}',
            confidence_json TEXT NOT NULL DEFAULT '{}',
            status TEXT NOT NULL,
            created_at TEXT NOT NULL,
            FOREIGN KEY(document_id) REFERENCES documents(id)
        );
        CREATE TABLE IF NOT EXISTS audit_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            entity_type TEXT NOT NULL,
            entity_id INTEGER,
            action TEXT NOT NULL,
            details_json TEXT NOT NULL DEFAULT '{}',
            created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_cash_reports_date ON cash_reports(movement_date);
        CREATE INDEX IF NOT EXISTS idx_tickets_number ON ticket_movements(ticket_number);
        CREATE INDEX IF NOT EXISTS idx_document_tickets_number ON document_ticket_movements(ticket_number);
        CREATE INDEX IF NOT EXISTS idx_documents_report ON documents(report_id);
        CREATE INDEX IF NOT EXISTS idx_deposits_date ON deposits(deposit_date);
        CREATE INDEX IF NOT EXISTS idx_deposits_report ON deposits(report_id);
        CREATE INDEX IF NOT EXISTS idx_ocr_document ON ocr_processings(document_id);
        """)
        _add_columns(con, "cash_reports", {
            "agency_name": "TEXT", "agency_id": "INTEGER REFERENCES agencies(id)", "total_sales": "REAL", "tickets_sold_count": "INTEGER",
            "tickets_returned_count": "INTEGER", "tickets_exchanged_count": "INTEGER",
            "tickets_rescheduled_count": "INTEGER", "courtesies_count": "INTEGER",
            "other_totals_json": "TEXT NOT NULL DEFAULT '{}'",
        })
        _add_columns(con, "documents", {
            "original_name": "TEXT", "sha256": "TEXT", "mime_type": "TEXT",
            "status": "TEXT NOT NULL DEFAULT 'confirmed'", "raw_ocr": "TEXT", "operation_date": "TEXT",
        })
        _add_columns(con, "ocr_processings", {
            "provider": "TEXT", "model": "TEXT", "response_id": "TEXT",
            "raw_output_json": "TEXT", "reviewed_json": "TEXT", "error_code": "TEXT",
            "prompt_version": "TEXT", "reviewed_at": "TEXT",
        })
        _add_columns(con, "ticket_movements", {
            "amount": "REAL", "related_ticket_number": "TEXT", "document_id": "INTEGER REFERENCES documents(id)",
            "observations": "TEXT", "created_at": "TEXT",
        })
        con.execute("CREATE INDEX IF NOT EXISTS idx_cash_reports_agency ON cash_reports(agency_id)")
        con.execute("""INSERT OR IGNORE INTO agencies(name,created_at)
            SELECT DISTINCT agency_name,COALESCE(created_at,CURRENT_TIMESTAMP)
            FROM cash_reports WHERE agency_name IS NOT NULL AND TRIM(agency_name)<>''""")
        con.execute("""UPDATE cash_reports SET agency_id=(
            SELECT id FROM agencies WHERE agencies.name=cash_reports.agency_name)
            WHERE agency_id IS NULL AND agency_name IS NOT NULL""")
        # Bring legacy deposit values into the dedicated table exactly once.
        # The original columns remain untouched for backward compatibility.
        con.execute("""INSERT INTO deposits(report_id,deposit_date,amount,notes,created_at)
            SELECT r.id,r.deposit_date,r.deposit_amount,r.deposit_notes,
                   COALESCE(r.created_at,CURRENT_TIMESTAMP)
            FROM cash_reports r
            WHERE r.deposit_amount IS NOT NULL
              AND NOT EXISTS (SELECT 1 FROM deposits d WHERE d.report_id=r.id)""")

