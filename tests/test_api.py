import asyncio
import io
import sqlite3
import tempfile
import unittest
import zipfile
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from fastapi import HTTPException
import httpx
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
            patch.dict("os.environ", {"DOCUMENT_READER": "tesseract"}),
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

    def test_report_can_be_edited_and_deleted_without_erasing_deposit(self):
        created = self.create_report()
        app_module.create_deposit(app_module.Deposit(report_id=created["id"], amount=100))
        detail = app_module.get_report(created["id"])
        updated = app_module.update_report(created["id"], app_module.Report(
            movement_date=detail["movement_date"], cash=650, amount_to_deposit=650,
            tickets=[{"ticket_number":"999888777","movement_type":"Trocado","amount":10}],
            other_totals={"Taxa":2.5},
        ))
        self.assertEqual(updated["id"], created["id"])
        changed = app_module.get_report(created["id"])
        self.assertEqual(changed["cash"], 650)
        self.assertEqual(changed["tickets"][0]["ticket_number"], "999888777")
        self.assertEqual(changed["other_totals"], {"Taxa":2.5})
        deleted = app_module.delete_report(created["id"])
        self.assertEqual(deleted["id"], created["id"])
        self.assertEqual(app_module.list_reports(), [])
        deposit = app_module.list_deposits()[0]
        self.assertIsNone(deposit["report_id"])
        self.assertEqual(deposit["amount"], 100)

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
            first_doc = app_module.confirm_document(app_module.DocumentReview(**first["review"]))
            result = app_module.confirm_ticket_document(app_module.TicketDocument(
                document_id=first_doc["document_id"], operation_date="2026-12-10",
                tickets=[{"ticket_number":"555666777","movement_type":"Devolvido"}],
            ))
            second = app_module._process_content(self.make_png(), "returned-2.png", "returned_tickets")
            second_doc = app_module.confirm_document(app_module.DocumentReview(**second["review"]))
            repeated = app_module.confirm_ticket_document(app_module.TicketDocument(
                document_id=second_doc["document_id"], operation_date="2026-12-11",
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

    def test_document_image_is_temporary_and_only_review_data_is_saved_on_confirmation(self):
        with patch.object(app_module, "run_tesseract", return_value=("RESUMO DE CAIXA RCA\nDinheiro R$ 12,00", 0.92)):
            document = app_module._process_content(self.make_png(), "rca.png")
        self.assertEqual(document["document_type"], "cash_report")
        self.assertEqual(list(self.uploads.iterdir()), [])
        with database.database() as con:
            self.assertEqual(con.execute("SELECT COUNT(*) FROM documents").fetchone()[0], 0)
        confirmed = app_module.confirm_document(app_module.DocumentReview(**document["review"]))
        with database.database() as con:
            processing = con.execute("SELECT raw_text,extracted_json FROM ocr_processings WHERE document_id=?",
                                     (confirmed["document_id"],)).fetchone()
        self.assertEqual(processing["raw_text"], "")
        self.assertEqual(processing["extracted_json"], "{}")
        saved = self.create_report(source_image=document["filename"], raw_ocr=document["raw_ocr"])
        self.assertEqual(saved["id"], 1)
        with self.assertRaises(HTTPException) as error:
            app_module.cancel_document(confirmed["document_id"])
        self.assertEqual(error.exception.status_code, 409)
        with database.database() as con:
            row = con.execute("SELECT stored_path FROM documents WHERE id=?", (confirmed["document_id"],)).fetchone()
        self.assertEqual(row["stored_path"], "")

    def test_invalid_image_rejected_without_writing_files(self):
        with self.assertRaises(HTTPException) as error:
            app_module._process_content(b"not an image", "fake.png")
        self.assertEqual(error.exception.status_code, 415)
        with patch.object(app_module, "run_tesseract", return_value=("", None)):
            document = app_module._process_content(self.make_png(), "receipt.png")
        self.assertEqual(list(self.uploads.iterdir()), [])
        self.assertIsNone(document.get("document_id"))

    def test_cancel_before_confirmation_does_not_persist_extraction(self):
        with patch.object(app_module, "run_tesseract", return_value=("", None)):
            app_module._process_content(self.make_png(), "receipt.png")
        with database.database() as con:
            self.assertEqual(con.execute("SELECT COUNT(*) FROM documents").fetchone()[0], 0)

    def test_health_check_uses_database(self):
        result = app_module.health()
        self.assertTrue(result["ok"])
        self.assertEqual(result["database"], "api.db")

    def test_http_image_processing_is_temporary_and_frontend_can_reach_api(self):
        async def request_image():
            transport = httpx.ASGITransport(app=app_module.app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                return await client.post("/api/documents/process", files={"file": ("recibo.png", self.make_png(), "image/png")})
        with patch.object(app_module, "run_tesseract", return_value=("valor R$ 25,00", 0.9)):
            response = asyncio.run(request_image())
        self.assertEqual(response.status_code, 200)
        self.assertIn("review", response.json())
        self.assertNotIn("image_url", response.json())
        self.assertEqual(list(self.uploads.iterdir()), [])
        with database.database() as con:
            self.assertEqual(con.execute("SELECT COUNT(*) FROM documents").fetchone()[0], 0)

    def test_http_report_create_edit_delete_flow(self):
        async def exercise():
            transport = httpx.ASGITransport(app=app_module.app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                created = await client.post("/api/reports", json={
                    "movement_date":"2026-12-15", "cash":100,
                    "tickets":[{"ticket_number":"123456789","movement_type":"Devolvido"}],
                })
                report_id = created.json()["id"]
                detail = await client.get(f"/api/reports/{report_id}")
                updated = await client.put(f"/api/reports/{report_id}", json={
                    "movement_date":"2026-12-15", "cash":200,
                    "tickets":[{"ticket_number":"987654321","movement_type":"Trocado"}],
                })
                deleted = await client.delete(f"/api/reports/{report_id}")
                return created, detail, updated, deleted
        with patch.dict("os.environ", {"REQUIRE_AUTH":"false"}):
            created, detail, updated, deleted = asyncio.run(exercise())
        self.assertEqual(created.status_code, 200)
        self.assertEqual(detail.json()["tickets"][0]["ticket_number"], "123456789")
        self.assertEqual(updated.status_code, 200)
        self.assertEqual(deleted.status_code, 200)

    def test_authenticated_api_requires_supabase_owner_session(self):
        async def request_reports(headers):
            transport = httpx.ASGITransport(app=app_module.app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                return await client.get("/api/reports", headers=headers)
        with patch.dict("os.environ", {"REQUIRE_AUTH":"true", "CORS_ORIGINS":"https://caixa.example"}), \
             patch.object(app_module, "_supabase_auth", return_value={"id":"owner-123"}) as verify:
            response = asyncio.run(request_reports({"Authorization":"Bearer test-session"}))
            denied = asyncio.run(request_reports({}))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(denied.status_code, 401)
        verify.assert_called_once()

    def test_supabase_auth_rejects_accounts_other_than_configured_owner(self):
        with patch.dict("os.environ", {"SUPABASE_URL":"https://project.supabase.co", "SUPABASE_ANON_KEY":"anon", "APP_OWNER_USER_ID":"owner-123"}), \
             patch.object(app_module, "_supabase_auth", wraps=app_module._supabase_auth):
            with patch("urllib.request.urlopen") as urlopen:
                class FakeResponse:
                    def __enter__(self): return self
                    def __exit__(self, *args): return False
                    def read(self): return b'{"id":"different-user"}'
                urlopen.return_value = FakeResponse()
                with self.assertRaises(HTTPException) as error:
                    app_module._supabase_auth("GET", "/auth/v1/user", token="jwt")
        self.assertEqual(error.exception.status_code, 403)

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
        self.assertFalse((Path(self.tmp.name) / "backups").exists())
        with zipfile.ZipFile(io.BytesIO(response.body)) as archive:
            self.assertIn("controle_caixa.db", archive.namelist())
            self.assertIn("uploads/original.png", archive.namelist())
            with closing(sqlite3.connect(":memory:")) as snapshot:
                snapshot.deserialize(archive.read("controle_caixa.db"))
                self.assertEqual(snapshot.execute("SELECT COUNT(*) FROM cash_reports").fetchone()[0], 1)


if __name__ == "__main__":
    unittest.main()
