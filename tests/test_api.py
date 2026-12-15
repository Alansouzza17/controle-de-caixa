import io
import sqlite3
import tempfile
import unittest
import zipfile
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from fastapi import HTTPException
from PIL import Image

import app as app_module
import database


class DatabaseMigrationTests(unittest.TestCase):
    def test_additive_migration_preserves_legacy_report_and_imports_deposit(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "legacy.db"
            with closing(sqlite3.connect(path)) as con:
                con.executescript("""
                    CREATE TABLE cash_reports (
                      id INTEGER PRIMARY KEY AUTOINCREMENT, movement_date TEXT NOT NULL,
                      cash REAL DEFAULT 0, credit REAL DEFAULT 0, debit REAL DEFAULT 0,
                      pix REAL DEFAULT 0, card_total REAL DEFAULT 0, amount_to_deposit REAL DEFAULT 0,
                      deposit_date TEXT, deposit_amount REAL, deposit_notes TEXT, source_image TEXT,
                      raw_ocr TEXT, created_at TEXT NOT NULL
                    );
                    CREATE TABLE ticket_movements (
                      id INTEGER PRIMARY KEY AUTOINCREMENT, report_id INTEGER NOT NULL,
                      ticket_number TEXT NOT NULL, movement_type TEXT NOT NULL
                    );
                    CREATE TABLE documents (
                      id INTEGER PRIMARY KEY AUTOINCREMENT, report_id INTEGER, filename TEXT NOT NULL,
                      document_type TEXT NOT NULL, stored_path TEXT NOT NULL, created_at TEXT NOT NULL
                    );
                    INSERT INTO cash_reports(movement_date,cash,deposit_amount,created_at)
                      VALUES('2026-01-01',123.45,120,'2026-01-01T10:00:00');
                """)
                con.commit()
            with patch.object(database, "DB_PATH", path):
                database.init_db()
                with database.database() as con:
                    report = con.execute("SELECT cash,deposit_amount,total_sales FROM cash_reports WHERE id=1").fetchone()
                    deposit = con.execute("SELECT report_id,amount FROM deposits WHERE report_id=1").fetchone()
            self.assertEqual(report["cash"], 123.45)
            self.assertEqual(report["deposit_amount"], 120)
            self.assertIsNone(report["total_sales"])
            self.assertEqual(deposit["amount"], 120)


class ReportAndDepositApiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.db_path = root / "api.db"
        self.uploads = root / "uploads"
        self.uploads.mkdir()
        self.patches = [
            patch.object(database, "DB_PATH", self.db_path),
            patch.object(app_module, "UPLOADS", self.uploads),
            patch.object(app_module, "DB", self.db_path),
            patch.object(app_module, "BASE", root),
        ]
        for item in self.patches:
            item.start()
        database.init_db()

    def tearDown(self):
        for item in reversed(self.patches):
            item.stop()
        self.tmp.cleanup()

    def create_report(self, **extra):
        payload = {"movement_date":"2026-12-15", "cash":500, "amount_to_deposit":500,
                   "tickets_returned_count":1,
                   "tickets":[{"ticket_number":"123456789","movement_type":"Devolvido","amount":25}]}
        payload.update(extra)
        return app_module.create_report(app_module.Report(**payload))

    def test_report_and_individual_ticket_are_persisted(self):
        response = self.create_report()
        self.assertEqual(response["id"], 1)
        ticket = app_module.find_ticket("123-456-789")
        self.assertEqual(ticket[0]["movement_type"], "Devolvido")
        self.assertEqual(ticket[0]["amount"], 25)

    def test_duplicate_ticket_inside_document_is_rejected(self):
        with self.assertRaises(HTTPException) as error:
            self.create_report(tickets=[
                {"ticket_number":"123456789","movement_type":"Devolvido"},
                {"ticket_number":"123456789","movement_type":"Devolvido"},
            ])
        self.assertEqual(error.exception.status_code, 409)

    def test_deposit_reconciliation_and_exports(self):
        self.create_report()
        result = app_module.create_deposit(app_module.Deposit(report_id=1, amount=495))
        self.assertEqual(result["id"], 1)
        row = app_module.list_deposits()[0]
        self.assertEqual(row["reconciliation_status"], "divergente")
        self.assertEqual(row["difference"], -5)
        csv_response = app_module.export_csv()
        csv_body = csv_response.body
        self.assertIn(b"movement_date", csv_body)
        excel = app_module.export_xlsx()
        excel_body = excel.body
        self.assertTrue(excel_body.startswith(b"PK"))
        from openpyxl import load_workbook
        workbook = load_workbook(io.BytesIO(excel_body), read_only=True)
        self.assertIn("Bilhetes", workbook.sheetnames)
        tickets_csv = app_module.export_tickets_csv().body
        self.assertIn(b"123456789", tickets_csv)
        self.assertEqual(app_module.dashboard()["pending_deposits"], 0)

    def test_partial_deposits_reconcile_as_a_group(self):
        self.create_report()
        app_module.create_deposit(app_module.Deposit(report_id=1, amount=200))
        app_module.create_deposit(app_module.Deposit(report_id=1, amount=300))
        deposits = app_module.list_deposits()
        self.assertEqual(len(deposits), 2)
        self.assertTrue(all(row["reconciliation_status"] == "conferido" for row in deposits))
        self.assertTrue(all(row["report_deposited_total"] == 500 for row in deposits))

    def test_unlinked_ticket_document_is_searchable_and_duplicates_are_flagged(self):
        with patch.object(app_module, "run_tesseract", return_value=("Bilhetes devolvidos", 0.9)):
            first = app_module._process_content(self.make_png(), "returned-1.png", "returned_tickets")
            result = app_module.confirm_ticket_document(app_module.TicketDocument(
                document_id=first["document_id"], operation_date="2026-12-10",
                tickets=[{"ticket_number":"555666777","movement_type":"Devolvido"}],
            ))
            second = app_module._process_content(self.make_png(), "returned-2.png", "returned_tickets")
            repeated = app_module.confirm_ticket_document(app_module.TicketDocument(
                document_id=second["document_id"], operation_date="2026-12-11",
                tickets=[{"ticket_number":"555666777","movement_type":"Devolvido"}],
            ))
        self.assertEqual(result["ticket_count"], 1)
        self.assertEqual(len(repeated["possible_duplicates"]), 1)
        history = app_module.find_ticket("555666777")
        self.assertEqual(len(history), 2)
        self.assertIsNone(history[0]["report_id"])
        self.assertEqual(history[0]["document_filename"], second["filename"])

    def test_monthly_report_groups_by_month(self):
        self.create_report(movement_date="2026-12-15")
        rows = app_module.monthly_reports(2026)
        self.assertEqual(rows[0]["month"], "2026-12")
        self.assertEqual(rows[0]["report_count"], 1)

    def test_omitted_values_remain_unknown_and_dashboard_filters_tickets(self):
        self.create_report(movement_date="2026-12-15", cash=None, tickets=[])
        report = app_module.list_reports()[0]
        self.assertIsNone(report["cash"])
        filtered = app_module.dashboard(movement_type="Devolvido")
        self.assertEqual(filtered["tickets_returned"], 1)
        self.assertEqual(filtered["tickets_exchanged"], 0)

    def make_png(self):
        image = Image.new("RGB", (40, 30), "white")
        content = io.BytesIO()
        image.save(content, format="PNG")
        return content.getvalue()

    def test_document_review_cancel_confirm_and_original_image(self):
        with patch.object(app_module, "run_tesseract", return_value=("RESUMO DE CAIXA RCA\nDinheiro R$ 12,00", 0.92)):
            document = app_module._process_content(self.make_png(), "rca.png")
        self.assertEqual(document["document_type"], "cash_report")
        original = app_module.document_image(document["document_id"])
        self.assertTrue(Path(original.path).is_file())
        saved = self.create_report(source_image=document["filename"], raw_ocr=document["raw_ocr"])
        self.assertEqual(saved["id"], 1)
        with self.assertRaises(HTTPException) as error:
            app_module.cancel_document(document["document_id"])
        self.assertEqual(error.exception.status_code, 409)

    def test_invalid_image_rejected_and_cancelled_image_retained(self):
        with self.assertRaises(HTTPException) as error:
            app_module._process_content(b"not an image", "fake.png")
        self.assertEqual(error.exception.status_code, 415)
        with patch.object(app_module, "run_tesseract", return_value=("", None)):
            document = app_module._process_content(self.make_png(), "receipt.png")
        app_module.cancel_document(document["document_id"])
        self.assertTrue(Path(app_module.document_image(document["document_id"]).path).is_file())

    def test_missing_tesseract_keeps_document_for_manual_review(self):
        with patch.object(app_module, "run_tesseract", side_effect=FileNotFoundError("tesseract missing")):
            document = app_module._process_content(self.make_png(), "manual-review.png")
        self.assertEqual(document["raw_ocr"], "")
        self.assertIn("OCR local indisponível", document["status"])
        self.assertEqual(document["document_type"], "unknown")

    def test_downloadable_backup_contains_database(self):
        self.create_report()
        (self.uploads / "original.png").write_bytes(b"original-image")
        response = app_module.create_backup()
        self.assertTrue(Path(response.path).is_file())
        with zipfile.ZipFile(response.path) as archive:
            self.assertIn("controle_caixa.db", archive.namelist())
            self.assertIn("uploads/original.png", archive.namelist())


if __name__ == "__main__":
    unittest.main()
