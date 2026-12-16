"""Gemini image reader using inline bytes and structured JSON output."""
from __future__ import annotations

import os

from services.openai_reader import DocumentReading, INSTRUCTIONS, PROMPT_VERSION, ReaderNotConfigured


def read_image(image: bytes, mime_type: str) -> dict:
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key:
        raise ReaderNotConfigured("GEMINI_API_KEY não configurada no servidor.")

    from google import genai
    from google.genai import types

    model = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite").strip()
    client = genai.Client(api_key=api_key)
    response = client.models.generate_content(
        model=model,
        contents=[
            INSTRUCTIONS + "\nRetorne apenas os campos legíveis. Nunca adivinhe números, datas ou estabelecimento.",
            types.Part.from_bytes(data=image, mime_type=mime_type),
        ],
        config=types.GenerateContentConfig(
            response_mime_type="application/json",
            response_schema=DocumentReading,
            temperature=0,
        ),
    )
    if not response.text:
        raise ValueError("A IA não retornou conteúdo estruturado.")
    reading = DocumentReading.model_validate_json(response.text)
    data = reading.model_dump()
    extracted = {"document_type": data.pop("document_type"), "raw_text": data.pop("raw_text")}
    confidence: dict[str, float | None] = {}
    field_meta: dict[str, dict] = {}
    for key, item in data.items():
        if key == "ticket_candidates":
            extracted[key] = item
            confidence[key] = min((ticket["confidence"] for ticket in item), default=None)
            field_meta[key] = {
                "evidence": "; ".join(ticket["evidence"] for ticket in item),
                "origin": "found" if item else "not_found",
            }
            continue
        extracted[key] = item["value"]
        confidence[key] = item["confidence"]
        field_meta[key] = {"evidence": item["evidence"], "origin": item["origin"]}
    values = [value for value in confidence.values() if value is not None]
    confidence["overall"] = round(sum(values) / len(values), 3) if values else None
    return {
        "extracted": extracted,
        "confidence": confidence,
        "field_meta": field_meta,
        "provider": "gemini",
        "model": model,
        "response_id": None,
        "raw_output": None,
        "prompt_version": PROMPT_VERSION,
    }
