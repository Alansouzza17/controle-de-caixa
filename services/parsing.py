"""Heuristic field extraction; all extracted values require human review."""
from __future__ import annotations

import re
from datetime import datetime


MONEY = r"(?:R\$\s*)?(-?\d{1,3}(?:\.\d{3})*(?:,\d{2})|-?\d+(?:[,.]\d{2})?)"
FIELD_PATTERNS = {
    "cash": r"dinheiro|esp[eé]cie|em esp[eé]cie",
    "credit": r"cr[eé]dito",
    "debit": r"d[eé]bito",
    "pix": r"\bpix\b",
    "card_total": r"total\s+(?:de\s+)?cart(?:a|ã)o|total\s+cartoes|cart(?:a|ã)o\s+(?:de\s+)?(?:cr[eé]dito|d[eé]bito)",
    "total_sales": r"total\s+(?:de\s+)?vendas|vendas\s+total",
    "amount_to_deposit": r"valor\s+a\s+depositar|a\s+depositar|dep[oó]sito\s+previsto",
    "deposit_amount": r"valor\s+(?:do\s+)?dep[oó]sito|valor\s+depositado|valor\s+total",
    "bank": r"banco",
    "authentication_number": r"autentica[cç][aã]o|controle\s+da\s+opera[cç][aã]o",
    "operation_id": r"opera[cç][aã]o\s*(?:n[uú]mero|n[º°.]?)?",
    "agency_name": r"ag[eê]ncia\s*[:#-]?\s*[A-Z0-9 /-]+",
}
COUNT_PATTERNS = {
    "tickets_sold_count": r"(?:bilhetes?|passagens?)\s+(?:vendid[oa]s?|emitid[oa]s?)",
    "tickets_returned_count": r"(?:bilhetes?|passagens?)\s+devolvid[oa]s?",
    "tickets_exchanged_count": r"(?:bilhetes?|passagens?)\s+trocad[oa]s?",
    "tickets_rescheduled_count": r"(?:bilhetes?|passagens?)\s+remarcad[oa]s?",
    "courtesies_count": r"cortesias?",
    "cash_note_count": r"(?:quantidade\s+de\s+)?(?:c[eé]dulas?|notas?)",
}


def _to_number(value: str) -> float:
    value = value.strip().replace("R$", "").replace(" ", "")
    if "," in value:
        value = value.replace(".", "").replace(",", ".")
    return float(value)


def _value_after_label(text: str, label: str, numeric: str = MONEY, exclude: str | None = None):
    for line in text.splitlines():
        if re.search(label, line, re.I):
            if exclude and re.search(exclude, line, re.I):
                continue
            m = re.search(numeric, line, re.I)
            if m:
                return m.group(1) if numeric == MONEY else m.group(1)
    return None


def parse_document(text: str) -> dict:
    """Return identified fields only, never synthetic zeroes or inferred values."""
    result: dict = {"raw_text": text, "document_type": identify_document(text)}
    if not text.strip():
        return result
    candidates = []
    movement = {
        "returned_tickets": "Devolvido", "exchanged_tickets": "Trocado",
        "rescheduled_tickets": "Remarcado", "courtesies": "Cortesia emitida",
    }.get(result["document_type"])
    if movement:
        for line in text.splitlines():
            if re.search(r"bilhete|passagem|cortesia", line, re.I):
                for number in re.findall(r"(?<!\d)\d{6,20}(?!\d)", line):
                    candidates.append({"ticket_number": number, "movement_type": movement})
    if candidates:
        result["ticket_candidates"] = candidates

    for field, pattern in FIELD_PATTERNS.items():
        if field in {"bank", "authentication_number", "operation_id", "agency_name"}:
            continue
        raw = _value_after_label(text, pattern, exclude=r"cart(?:a|ã)o" if field == "credit" else None)
        if raw is not None:
            try:
                result[field] = _to_number(raw)
            except ValueError:
                pass
    for field, pattern in COUNT_PATTERNS.items():
        raw = _value_after_label(text, pattern, r"\b(\d{1,6})\b")
        if raw is not None:
            result[field] = int(raw)

    date_match = re.search(r"\b(\d{2})[./-](\d{2})[./-](\d{4})\b", text)
    if date_match:
        d, m, y = date_match.groups()
        try:
            date = datetime(int(y), int(m), int(d)).date().isoformat()
            result["deposit_date" if result["document_type"] == "deposit_receipt" else "movement_date"] = date
        except ValueError:
            pass
    time_match = re.search(r"\b([01]?\d|2[0-3]):[0-5]\d(?::[0-5]\d)?\b", text)
    if time_match and result["document_type"] == "deposit_receipt":
        result["deposit_time"] = time_match.group(0)
    account_match = re.search(r"(?:ag[eê]ncia\s*(?:e\s*)?conta|ag[eê]ncia/conta)\s*[:#-]?\s*([^\r\n]+)", text, re.I)
    if account_match:
        result["agency_account"] = account_match.group(1).strip()[:120]
    for field in ("bank", "authentication_number", "operation_id"):
        match = re.search(rf"(?:{FIELD_PATTERNS[field]})\s*[:#-]?\s*([^\r\n]+)", text, re.I)
        if match:
            result[field] = match.group(1).strip()[:120]
    agency = re.search(FIELD_PATTERNS["agency_name"], text, re.I)
    if agency:
        result["agency_name"] = agency.group(0).strip()[:120]
    return result


def identify_document(text: str) -> str:
    normalized = text.casefold()
    if any(word in normalized for word in ("comprovante", "autenticação", "autenticacao", "deposito", "depósito")):
        return "deposit_receipt"
    if any(word in normalized for word in ("resumo de caixa", "rca", "valor a depositar", "fechamento de caixa")):
        return "cash_report"
    if any(word in normalized for word in ("bilhete devolvido", "bilhetes devolvidos")):
        return "returned_tickets"
    if any(word in normalized for word in ("bilhete trocado", "bilhetes trocados")):
        return "exchanged_tickets"
    if any(word in normalized for word in ("bilhete remarcado", "bilhetes remarcados")):
        return "rescheduled_tickets"
    if "cortesia" in normalized:
        return "courtesies"
    return "unknown"
