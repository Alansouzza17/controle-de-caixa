import json
import os
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from services.openai_reader import DocumentReading
from services.gemini_reader import read_image


class GeminiReaderTests(unittest.TestCase):
    def test_structured_read_keeps_unreadable_fields_empty_without_network(self):
        def evidence():
            return {"value": None, "confidence": 0, "evidence": None, "origin": "not_found"}

        document = {
            "document_type": "unknown",
            "movement_date": evidence(), "agency_name": evidence(),
            "cash": evidence(), "credit": evidence(), "debit": evidence(), "pix": evidence(),
            "card_total": evidence(), "total_sales": evidence(), "amount_to_deposit": evidence(),
            "amount": evidence(), "tickets_sold_count": evidence(), "tickets_returned_count": evidence(),
            "tickets_exchanged_count": evidence(), "tickets_rescheduled_count": evidence(),
            "courtesies_count": evidence(), "bank": evidence(), "deposit_date": evidence(),
            "deposit_time": evidence(), "authentication_number": evidence(), "operation_id": evidence(),
            "agency_account": evidence(), "cash_note_count": evidence(), "cash_coin_count": evidence(),
            "ticket_candidates": [], "raw_text": "",
        }
        DocumentReading.model_validate(document)
        class FakeModels:
            def generate_content(self, **kwargs):
                self.kwargs = kwargs
                return SimpleNamespace(text=json.dumps(document))
        class FakeClient:
            def __init__(self): self.models = FakeModels()
        fake_client = FakeClient()
        with patch.dict(os.environ, {"GEMINI_API_KEY": "test-key", "GEMINI_MODEL": "gemini-3.5-flash-lite"}), \
             patch("google.genai.Client", return_value=fake_client):
            result = read_image(b"temporary-image-bytes", "image/png")
        self.assertEqual(result["provider"], "gemini")
        self.assertIsNone(result["extracted"]["amount"])
        self.assertEqual(result["field_meta"]["amount"]["origin"], "not_found")
        self.assertIn("response_schema", fake_client.models.kwargs["config"].model_dump())
        self.assertIsNone(result["raw_output"])


@unittest.skipUnless(os.getenv("TEST_DATABASE_URL"), "Defina TEST_DATABASE_URL para testar uma conexão PostgreSQL de teste.")
class PostgreSQLConnectivityTests(unittest.TestCase):
    def test_configured_postgresql_connection(self):
        import database
        with patch.dict(os.environ, {"DATABASE_URL": os.environ["TEST_DATABASE_URL"], "DATABASE_SSLMODE": "require"}):
            connection = database.connect()
            try:
                result = connection.execute("SELECT 1 AS ok").fetchone()
            finally:
                connection.close()
        self.assertEqual(result["ok"], 1)
