"""OpenAI Responses API document reader. No network call is made until read_image()."""
from __future__ import annotations

import base64
import os
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class Evidence(BaseModel):
    model_config = ConfigDict(extra="forbid")
    value: str | None
    confidence: float = Field(ge=0, le=1)
    evidence: str | None
    origin: Literal["found", "not_found", "calculated"]


class NumericEvidence(BaseModel):
    model_config = ConfigDict(extra="forbid")
    value: float | None
    confidence: float = Field(ge=0, le=1)
    evidence: str | None
    origin: Literal["found", "not_found", "calculated"]


class TicketReading(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ticket_number: str
    movement_type: Literal["Devolvido", "Trocado", "Remarcado", "Cortesia emitida", "Cortesia devolvida", "Não classificado"]
    amount: float | None
    related_ticket_number: str | None
    observations: str | None
    confidence: float = Field(ge=0, le=1)
    evidence: str


class DocumentReading(BaseModel):
    model_config = ConfigDict(extra="forbid")
    document_type: Literal["cash_report", "deposit_receipt", "returned_tickets", "exchanged_tickets", "rescheduled_tickets", "courtesies", "unknown"]
    movement_date: Evidence
    agency_name: Evidence
    cash: NumericEvidence
    credit: NumericEvidence
    debit: NumericEvidence
    pix: NumericEvidence
    card_total: NumericEvidence
    total_sales: NumericEvidence
    amount_to_deposit: NumericEvidence
    amount: NumericEvidence
    tickets_sold_count: NumericEvidence
    tickets_returned_count: NumericEvidence
    tickets_exchanged_count: NumericEvidence
    tickets_rescheduled_count: NumericEvidence
    courtesies_count: NumericEvidence
    bank: Evidence
    deposit_date: Evidence
    deposit_time: Evidence
    authentication_number: Evidence
    operation_id: Evidence
    agency_account: Evidence
    cash_note_count: NumericEvidence
    cash_coin_count: NumericEvidence
    ticket_candidates: list[TicketReading]
    raw_text: str


class ReaderNotConfigured(RuntimeError):
    pass


PROMPT_VERSION = "document-reading-v1"
INSTRUCTIONS = """Analise a imagem como documento financeiro brasileiro. Transcreva apenas o que estiver visível.
Não infira, complete ou calcule valores. Valores ausentes devem ser null, confiança 0,
origem not_found e evidência null. Para cada valor encontrado, inclua trecho visual curto
como evidência e confiança entre 0 e 1. O tipo unknown deve ser usado quando houver dúvida.
Datas devem preservar o formato visível. Não use conhecimento externo."""


def read_image(image: bytes, mime_type: str) -> dict:
    api_key = os.getenv("OPENAI_API_KEY", "").strip()
    if not api_key:
        raise ReaderNotConfigured("OPENAI_API_KEY não configurada no servidor.")
    from openai import OpenAI

    model = os.getenv("OPENAI_MODEL", "gpt-6.2-sol").strip() or "gpt-6.2-sol"
    client = OpenAI(api_key=api_key)
    data_url = f"data:{mime_type};base64,{base64.b64encode(image).decode('ascii')}"
    response = client.responses.parse(
        model=model,
        instructions=INSTRUCTIONS,
        input=[{"role": "user", "content": [
            {"type": "input_text", "text": "Leia os campos do documento e retorne somente a estrutura solicitada. Para tabelas de passagens, inclua cada linha legível separadamente sem corrigir ou completar números; registre a evidência textual de cada passagem."},
            {"type": "input_image", "image_url": data_url, "detail": "high"},
        ]}],
        text_format=DocumentReading,
    )
    parsed = response.output_parsed
    if parsed is None:
        raise RuntimeError("A OpenAI não retornou uma leitura estruturada completa.")
    reading = parsed.model_dump()
    extracted = {"document_type": reading["document_type"], "raw_text": reading.pop("raw_text")}
    confidence = {}
    evidence = {}
    for key, item in reading.items():
        if key == "document_type":
            continue
        if key == "ticket_candidates":
            extracted[key] = item
            confidence[key] = min((ticket["confidence"] for ticket in item), default=None)
            evidence[key] = {"evidence": "; ".join(ticket["evidence"] for ticket in item),
                             "origin": "found" if item else "not_found"}
            continue
        extracted[key] = item["value"]
        confidence[key] = item["confidence"]
        evidence[key] = {"evidence": item["evidence"], "origin": item["origin"]}
    confidence_values = [value for value in confidence.values() if value is not None]
    confidence["overall"] = round(sum(confidence_values) / len(confidence_values), 3) if confidence_values else None
    return {"extracted": extracted, "confidence": confidence, "field_meta": evidence,
            "provider": "openai", "model": model, "response_id": getattr(response, "id", None),
            "raw_output": response.model_dump(mode="json"), "prompt_version": PROMPT_VERSION}
