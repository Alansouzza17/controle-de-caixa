import unittest

from services.parsing import parse_document


class DocumentParsingTests(unittest.TestCase):
    def test_extracts_only_fields_present_in_cash_report(self):
        result = parse_document("""RESUMO DE CAIXA RCA
Data: 15/12/2026
Dinheiro R$ 1.234,56
PIX R$ 80,00
Bilhetes vendidos: 14""")
        self.assertEqual(result["document_type"], "cash_report")
        self.assertEqual(result["movement_date"], "2026-12-15")
        self.assertEqual(result["cash"], 1234.56)
        self.assertEqual(result["pix"], 80.0)
        self.assertEqual(result["tickets_sold_count"], 14)
        self.assertNotIn("credit", result)

    def test_detects_deposit_and_preserves_authentication_text(self):
        result = parse_document("""COMPROVANTE DE DEPÓSITO
Banco: Banco Local
Data: 02/03/2026
Horário: 14:32
Valor depositado R$ 950,00
Agência e conta: 1234 / 998877
Quantidade de cédulas: 12
Autenticação: ABC12345""")
        self.assertEqual(result["document_type"], "deposit_receipt")
        self.assertEqual(result["deposit_amount"], 950.0)
        self.assertEqual(result["deposit_date"], "2026-03-02")
        self.assertEqual(result["deposit_time"], "14:32")
        self.assertEqual(result["agency_account"], "1234 / 998877")
        self.assertEqual(result["cash_note_count"], 12)
        self.assertEqual(result["authentication_number"], "ABC12345")

    def test_ticket_candidates_are_explicitly_reviewable(self):
        result = parse_document("RELATÓRIO DE BILHETES DEVOLVIDOS\nBilhete 123456789")
        self.assertEqual(result["ticket_candidates"], [{"ticket_number": "123456789", "movement_type": "Devolvido"}])

    def test_card_credit_is_not_mistaken_for_credit_payment(self):
        result = parse_document("RESUMO DE CAIXA RCA\nCartão de crédito R$ 200,00\nCrédito R$ 75,00")
        self.assertEqual(result["card_total"], 200.0)
        self.assertEqual(result["credit"], 75.0)


if __name__ == "__main__":
    unittest.main()
