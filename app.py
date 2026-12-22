from __future__ import annotations

import csv
import io
import json
import re
import sqlite3
import sys
import uuid
import zipfile
import os
from contextlib import closing
from datetime import date, datetime
from pathlib import Path

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool
from python_multipart import MultipartParser
from python_multipart.multipart import parse_options_header
from pydantic import BaseModel, ConfigDict, Field
from dotenv import load_dotenv

import database as db
from database import BASE, database, init_db
from services.ocr import EXTENSIONS, normalize_image, run_tesseract, tesseract_available
from services.parsing import parse_document
from services.openai_reader import ReaderNotConfigured, read_image

DB = BASE / "controle_caixa.db"
load_dotenv(BASE / ".env")
ON_VERCEL = os.getenv("VERCEL", "").strip() == "1"


def auth_required() -> bool:
    return ON_VERCEL or os.getenv("REQUIRE_AUTH", "false").strip().lower() == "true"


if auth_required():
    production_required = ("DATABASE_URL", "SUPABASE_URL", "SUPABASE_ANON_KEY", "APP_OWNER_USER_ID")
    if not ON_VERCEL:
        production_required += ("CORS_ORIGINS",)
    missing_production = [key for key in production_required if not os.getenv(key, "").strip()]
    if missing_production:
        raise RuntimeError("Configuração de produção ausente: " + ", ".join(missing_production))
    if not os.getenv("DATABASE_URL", "").strip().lower().startswith(("postgres://", "postgresql://")):
        raise RuntimeError("DATABASE_URL precisa apontar ao PostgreSQL do Supabase em produção.")
UPLOADS = Path(os.getenv("UPLOADS_DIR", str(BASE / "uploads"))).expanduser()  # Legacy files, read only.
MAX_UPLOAD_BYTES = (4 if ON_VERCEL else 15) * 1024 * 1024
ALLOWED_MOVEMENTS = {"Devolvido", "Trocado", "Remarcado", "Cortesia emitida", "Cortesia devolvida"}

app = FastAPI(title="Controle Inteligente de Caixa", version="2.0.0")
allowed_origins = [origin.strip().rstrip("/") for origin in os.getenv(
    "CORS_ORIGINS", "" if ON_VERCEL else "http://localhost:8000,http://127.0.0.1:8000"
).split(",") if origin.strip()]
if auth_required() and "*" in allowed_origins:
    raise RuntimeError("CORS_ORIGINS precisa listar domínios específicos em produção; '*' não é permitido.")
app.add_middleware(CORSMiddleware, allow_origins=allowed_origins, allow_methods=["GET", "POST", "PUT", "DELETE"],
                   allow_headers=["Content-Type", "Authorization"],
                   expose_headers=["Content-Disposition"], allow_credentials=False)
@app.get("/static/config.js", include_in_schema=False)
def client_config():
    config = f'window.API_BASE_URL = ""; window.AUTH_REQUIRED = {str(auth_required()).lower()}; window.MAX_UPLOAD_BYTES = {MAX_UPLOAD_BYTES};'
    return Response(config, media_type="application/javascript", headers={"Cache-Control": "no-store"})


app.mount("/static", StaticFiles(directory=BASE / "static"), name="static")
init_db(legacy_data_migrations=not ON_VERCEL)


def _supabase_auth(method: str, path: str, *, token: str = "", payload: dict | None = None) -> dict:
    base = os.getenv("SUPABASE_URL", "").strip().rstrip("/")
    anon_key = os.getenv("SUPABASE_ANON_KEY", "").strip()
    owner_id = os.getenv("APP_OWNER_USER_ID", "").strip()
    if not base or not anon_key or not owner_id:
        raise HTTPException(503, "Autenticação Supabase não está configurada no servidor.")
    import urllib.error
    import urllib.request
    body = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"apikey": anon_key, "Accept": "application/json"}
    if body is not None:
        headers["Content-Type"] = "application/json"
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(base + path, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            result = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        if exc.code in (400, 401, 403):
            raise HTTPException(401, "Credenciais inválidas ou sessão expirada.") from None
        raise HTTPException(502, "Não foi possível validar a autenticação Supabase.") from None
    except Exception:
        raise HTTPException(502, "Não foi possível validar a autenticação Supabase.") from None
    user = result.get("user") if method == "POST" else result
    if not isinstance(user, dict) or str(user.get("id", "")) != owner_id:
        raise HTTPException(403, "Esta conta não está autorizada a acessar estes dados.")
    if method == "POST":
        result["user"] = {"id": user.get("id"), "email": user.get("email")}
    return result


@app.middleware("http")
async def protect_api(request: Request, call_next):
    if (auth_required()
            and request.url.path.startswith("/api/")
            and request.url.path not in {"/api/health", "/api/auth/session"}
            and request.method != "OPTIONS"):
        supplied = request.headers.get("Authorization", "")
        actual = supplied.removeprefix("Bearer ").strip() if supplied.startswith("Bearer ") else ""
        if not actual:
            return JSONResponse({"detail": "Acesso não autorizado."}, status_code=401)
        try:
            await run_in_threadpool(_supabase_auth, "GET", "/auth/v1/user", token=actual)
        except HTTPException as exc:
            return JSONResponse({"detail": exc.detail}, status_code=exc.status_code)
    return await call_next(request)


@app.post("/api/auth/session")
async def validate_session(request: Request, authorization: str | None = Header(default=None)):
    if not auth_required():
        return {"authenticated": True}
    actual = authorization.removeprefix("Bearer ").strip() if authorization and authorization.startswith("Bearer ") else ""
    if actual:
        await run_in_threadpool(_supabase_auth, "GET", "/auth/v1/user", token=actual)
        return {"authenticated": True}
    try:
        credentials = await request.json()
    except Exception:
        credentials = {}
    if not isinstance(credentials, dict) or not credentials.get("email") or not credentials.get("password"):
        raise HTTPException(401, "Informe o e-mail e a senha da conta autorizada.")
    result = await run_in_threadpool(
        _supabase_auth, "POST", "/auth/v1/token?grant_type=password",
        payload={"email": str(credentials["email"]), "password": str(credentials["password"])},
    )
    return {"authenticated": True, "access_token": result.get("access_token"),
            "expires_in": result.get("expires_in")}


class Ticket(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    ticket_number: str = Field(min_length=1, max_length=80)
    movement_type: str = Field(min_length=1, max_length=80)
    amount: float | None = Field(default=None, ge=0)
    related_ticket_number: str | None = Field(default=None, max_length=80)
    observations: str | None = Field(default=None, max_length=2000)


class Report(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    movement_date: str = Field(min_length=1, max_length=20)
    agency_name: str | None = Field(default=None, max_length=120)
    cash: float | None = Field(default=None, ge=0)
    credit: float | None = Field(default=None, ge=0)
    debit: float | None = Field(default=None, ge=0)
    pix: float | None = Field(default=None, ge=0)
    card_total: float | None = Field(default=None, ge=0)
    total_sales: float | None = Field(default=None, ge=0)
    amount_to_deposit: float | None = Field(default=None, ge=0)
    tickets_sold_count: int | None = Field(default=None, ge=0)
    tickets_returned_count: int | None = Field(default=None, ge=0)
    tickets_exchanged_count: int | None = Field(default=None, ge=0)
    tickets_rescheduled_count: int | None = Field(default=None, ge=0)
    courtesies_count: int | None = Field(default=None, ge=0)
    deposit_date: str | None = None
    deposit_amount: float | None = Field(default=None, ge=0)
    deposit_notes: str | None = Field(default=None, max_length=2000)
    source_image: str | None = Field(default=None, max_length=100)
    raw_ocr: str | None = Field(default=None, max_length=500_000)
    tickets: list[Ticket] = Field(default_factory=list, max_length=3000)
    other_totals: dict[str, float] = Field(default_factory=dict)


class Deposit(BaseModel):
    report_id: int | None = Field(default=None, gt=0)
    document_id: int | None = Field(default=None, gt=0)
    bank: str | None = Field(default=None, max_length=120)
    deposit_date: str | None = Field(default=None, max_length=20)
    deposit_time: str | None = Field(default=None, max_length=20)
    amount: float = Field(ge=0)
    authentication_number: str | None = Field(default=None, max_length=120)
    operation_id: str | None = Field(default=None, max_length=120)
    agency_account: str | None = Field(default=None, max_length=120)
    cash_note_count: int | None = Field(default=None, ge=0)
    notes: str | None = Field(default=None, max_length=2000)


class TicketDocument(BaseModel):
    document_id: int = Field(gt=0)
    operation_date: str = Field(min_length=1, max_length=20)
    movement_type: str | None = Field(default=None, max_length=80)
    tickets: list[Ticket] = Field(min_length=1, max_length=3000)


def _normalize_date(value: str | None) -> str | None:
    if not value:
        return None
    value = value.strip()
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%d.%m.%Y"):
        try:
            return datetime.strptime(value, fmt).date().isoformat()
        except ValueError:
            continue
    raise HTTPException(422, f"Data inválida: {value}. Use DD/MM/AAAA.")


def _ticket_number(value: str) -> str:
    return re.sub(r"\D", "", value)


def _audit(con, entity: str, entity_id: int | None, action: str, details: dict | None = None):
    con.execute(
        "INSERT INTO audit_log(entity_type,entity_id,action,details_json,created_at) VALUES(?,?,?,?,?)",
        (entity, entity_id, action, json.dumps(details or {}, ensure_ascii=False), datetime.now().isoformat(timespec="seconds")),
    )


def _record_human_review(con, document_id: int, reviewed: dict) -> None:
    row = con.execute("SELECT id,extracted_json FROM ocr_processings WHERE document_id=? ORDER BY id DESC LIMIT 1", (document_id,)).fetchone()
    if not row:
        return
    reviewed = {key: value for key, value in reviewed.items() if key not in {"raw_ocr", "source_image"}}
    original = json.loads(row["extracted_json"] or "{}")
    changed = sorted(key for key, value in reviewed.items() if key in original and original.get(key) != value)
    con.execute("UPDATE ocr_processings SET reviewed_json=?,reviewed_at=? WHERE id=?", (
        json.dumps(reviewed, ensure_ascii=False), datetime.now().isoformat(timespec="seconds"), row["id"],
    ))
    _audit(con, "document", document_id, "human_reviewed", {"changed_fields": changed})


@app.get("/")
def home():
    return FileResponse(BASE / "static" / "index.html")


async def _read_image_form(request: Request) -> tuple[bytes, str, str | None]:
    """Read multipart data without Starlette's spooled files."""
    content_type, options = parse_options_header(request.headers.get("content-type", ""))
    boundary = options.get(b"boundary")
    if content_type != b"multipart/form-data" or not boundary:
        raise HTTPException(415, "Envie a imagem como multipart/form-data.")
    body_limit = MAX_UPLOAD_BYTES + 64 * 1024
    length = request.headers.get("content-length")
    if length:
        try:
            if int(length) > body_limit:
                raise HTTPException(413, "Arquivo excede o limite permitido.")
        except ValueError:
            raise HTTPException(400, "Content-Length inválido.") from None
    parts: dict[str, tuple[str, bytes]] = {}
    headers: dict[bytes, bytes] = {}
    header_name, header_value, data = bytearray(), bytearray(), bytearray()
    name, filename = "", ""

    def part_begin():
        nonlocal name, filename
        headers.clear()
        data.clear()
        name, filename = "", ""

    def header_field(chunk, start, end):
        header_name.extend(chunk[start:end])

    def header_data(chunk, start, end):
        header_value.extend(chunk[start:end])

    def header_end():
        headers[bytes(header_name).lower()] = bytes(header_value)
        header_name.clear()
        header_value.clear()

    def headers_finished():
        nonlocal name, filename
        disposition, params = parse_options_header(headers.get(b"content-disposition", b""))
        name = params.get(b"name", b"").decode("utf-8", "replace")
        filename = params.get(b"filename", b"").decode("utf-8", "replace")
        if disposition != b"form-data" or name not in {"file", "document_type"} or name in parts:
            raise HTTPException(400, "Campo multipart inválido ou repetido.")

    def part_data(chunk, start, end):
        limit = MAX_UPLOAD_BYTES if name == "file" else 1024
        if len(data) + end - start > limit:
            raise HTTPException(413, "Arquivo ou campo excede o limite permitido.")
        data.extend(chunk[start:end])

    def part_end():
        parts[name] = (filename, bytes(data))

    parser = MultipartParser(boundary, {
        "on_part_begin": part_begin, "on_header_field": header_field,
        "on_header_value": header_data, "on_header_end": header_end,
        "on_headers_finished": headers_finished, "on_part_data": part_data,
        "on_part_end": part_end,
    })
    received = 0
    try:
        async for chunk in request.stream():
            received += len(chunk)
            if received > body_limit:
                raise HTTPException(413, "Arquivo excede o limite permitido.")
            parser.write(chunk)
        parser.finalize()
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(400, "Formulário de imagem inválido.") from None
    if "file" not in parts:
        raise HTTPException(422, "Informe o arquivo da imagem.")
    filename, content = parts["file"]
    selected = parts.get("document_type", ("", b""))[1].decode("utf-8", "replace") or None
    return content, filename, selected


def _process_content(content: bytes, original_name: str | None = None, selected_type: str | None = None) -> dict:
    if not content:
        raise HTTPException(400, "O arquivo está vazio.")
    if len(content) > MAX_UPLOAD_BYTES:
        raise HTTPException(413, "Arquivo excede o limite permitido.")
    try:
        image, image_format = normalize_image(content)
    except Exception as exc:
        raise HTTPException(415, str(exc) or "Imagem inválida.") from exc

    # The image is processed from memory only. Nothing below this point writes
    # the uploaded bytes (or a data URL) to disk or to the database.
    filename = f"{uuid.uuid4().hex}{EXTENSIONS[image_format]}"
    reader = os.getenv("DOCUMENT_READER", "gemini").strip().lower()
    raw_text, confidence, engine, status = "", {}, reader, ""
    field_meta, provider, model, response_id, raw_output, prompt_version, error_code = {}, None, None, None, None, None, None
    if reader == "gemini":
        try:
            from services.gemini_reader import read_image as read_gemini_image
            result = read_gemini_image(content, f"image/{'jpeg' if image_format == 'JPEG' else image_format.lower()}")
            extracted, confidence, field_meta = result["extracted"], result["confidence"], result["field_meta"]
            provider, model, response_id = result["provider"], result["model"], result["response_id"]
            raw_output, prompt_version = result["raw_output"], result["prompt_version"]
            raw_text = extracted.get("raw_text", "") or ""
            status = "Leitura Gemini concluída. Confira os campos e evidências antes de confirmar."
        except ReaderNotConfigured as exc:
            extracted = {"document_type": "unknown", "raw_text": ""}
            error_code, status = "gemini_not_configured", str(exc) + " A imagem não foi salva; revise os campos manualmente."
        except Exception:
            extracted = {"document_type": "unknown", "raw_text": ""}
            error_code, status = "gemini_read_failed", "Falha na leitura Gemini; revise manualmente. A imagem não foi salva."
    elif reader == "openai":
        if os.getenv("ALLOW_PAID_AI", "false").strip().lower() != "true":
            image.close()
            raise HTTPException(503, "O leitor OpenAI está desativado para evitar chamadas pagas.")
        try:
            result = read_image(content, f"image/{'jpeg' if image_format == 'JPEG' else image_format.lower()}")
            extracted, confidence, field_meta = result["extracted"], result["confidence"], result["field_meta"]
            provider, model, response_id = result["provider"], result["model"], result["response_id"]
            raw_output, prompt_version = result["raw_output"], result["prompt_version"]
            raw_text = extracted.get("raw_text", "") or ""
            status = "Leitura OpenAI concluída. Confira os campos e evidências antes de confirmar."
        except ReaderNotConfigured as exc:
            extracted = {"document_type": "unknown", "raw_text": ""}
            error_code, status = "openai_not_configured", str(exc) + " Configure DOCUMENT_READER=tesseract para usar o OCR local."
        except Exception as exc:
            extracted = {"document_type": "unknown", "raw_text": ""}
            error_code, status = "openai_read_failed", "Falha na leitura OpenAI; revise manualmente."
    elif reader == "tesseract":
        engine = "tesseract"
        try:
            raw_text, score = run_tesseract(image)
            extracted = parse_document(raw_text)
            confidence = {key: round(score, 3) if score is not None else None for key in extracted if key not in {"raw_text", "document_type"}}
            confidence["overall"] = round(score, 3) if score is not None else None
            status = "OCR local concluído. Confira os campos antes de confirmar."
        except Exception as exc:
            engine, error_code = "unavailable", "tesseract_unavailable"
            extracted = {"document_type": "unknown", "raw_text": ""}
            status = "Imagem recebida. OCR local indisponível; revise manualmente e confirme que o Tesseract está instalado."
            if str(exc): status += f" ({str(exc)[:160]})"
    else:
        image.close()
        raise HTTPException(500, "DOCUMENT_READER inválido. Use gemini, openai ou tesseract.")
    image.close()
    detected_type = selected_type or extracted.get("document_type", "unknown")
    if selected_type:
        extracted["document_type"] = selected_type
    confidence_by_field = confidence
    return {
        "filename": filename, "raw_ocr": raw_text,
        "extracted": extracted, "confidence": confidence_by_field, "field_meta": field_meta,
        "document_type": detected_type, "status": status,
        "review": {
            "filename": filename, "original_name": Path(original_name or "imagem").name[:255],
            "document_type": detected_type,
            "mime_type": f"image/{'jpeg' if image_format == 'JPEG' else image_format.lower()}",
            "engine": engine, "provider": provider, "model": model, "response_id": response_id,
            "raw_ocr": raw_text, "extracted": extracted, "confidence": confidence_by_field,
            "error_code": error_code, "prompt_version": prompt_version,
        },
    }


@app.post("/api/ocr")
async def ocr(request: Request):
    """Compatibility endpoint used by the original interface."""
    content, filename, _ = await _read_image_form(request)
    result = await run_in_threadpool(_process_content, content, filename)
    return {**result, "status": result["status"]}


@app.post("/api/documents/process")
async def process_document(request: Request):
    content, filename, document_type = await _read_image_form(request)
    allowed = {"cash_report", "deposit_receipt", "returned_tickets", "exchanged_tickets", "rescheduled_tickets", "courtesies", "unknown"}
    if document_type and document_type not in allowed:
        raise HTTPException(422, "Tipo de documento inválido.")
    return await run_in_threadpool(_process_content, content, filename, document_type)


class DocumentReview(BaseModel):
    filename: str = Field(min_length=1, max_length=100)
    original_name: str = Field(max_length=255)
    document_type: str = Field(max_length=40)
    mime_type: str = Field(max_length=40)
    engine: str = Field(max_length=40)
    provider: str | None = Field(default=None, max_length=40)
    model: str | None = Field(default=None, max_length=120)
    response_id: str | None = Field(default=None, max_length=200)
    raw_ocr: str = Field(default="", max_length=500_000)
    extracted: dict = Field(default_factory=dict)
    confidence: dict = Field(default_factory=dict)
    error_code: str | None = Field(default=None, max_length=80)
    prompt_version: str | None = Field(default=None, max_length=80)


@app.post("/api/documents/confirm")
def confirm_document(review: DocumentReview):
    """Persist extracted data only after the user explicitly confirms it."""
    if Path(review.filename).name != review.filename or not re.fullmatch(r"[0-9a-f]{32}\.(jpg|png|webp)", review.filename):
        raise HTTPException(422, "Identificador de documento inválido.")
    if review.mime_type not in {"image/jpeg", "image/png", "image/webp"}:
        raise HTTPException(422, "Formato de imagem inválido.")
    now = datetime.now().isoformat(timespec="seconds")
    # The next report, deposit or ticket submission stores the reviewed values.
    # Do not persist the original OCR output before that submission succeeds.
    with database() as con:
        existing = con.execute("SELECT id,status,document_type FROM documents WHERE filename=?", (review.filename,)).fetchone()
        if existing:
            if existing["status"] != "pending_review" or existing["document_type"] != review.document_type:
                raise HTTPException(409, "Este documento já foi confirmado ou cancelado.")
            return {"document_id": existing["id"], "filename": review.filename}
        cur = con.execute("""INSERT INTO documents
            (filename,original_name,document_type,stored_path,created_at,mime_type,status,raw_ocr)
            VALUES(?,?,?,?,?,?,?,?)""", (
            review.filename, review.original_name, review.document_type, "", now,
            review.mime_type, "pending_review", "",
        ))
        doc_id = cur.lastrowid
        con.execute("""INSERT INTO ocr_processings
            (document_id,engine,raw_text,extracted_json,confidence_json,status,created_at,
             provider,model,response_id,error_code,prompt_version)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""", (
            doc_id, review.engine, "",
            "{}", "{}",
            "pending_review", now, review.provider, review.model, review.response_id,
            review.error_code, review.prompt_version,
        ))
        _audit(con, "document", doc_id, "confirmed_for_review", {"document_type": review.document_type})
    return {"document_id": doc_id, "filename": review.filename}


@app.get("/api/documents/{document_id}/image")
def document_image(document_id: int):
    with database() as con:
        row = con.execute("SELECT stored_path FROM documents WHERE id=?", (document_id,)).fetchone()
    if not row:
        raise HTTPException(404, "Documento não encontrado.")
    path = Path(row["stored_path"]).resolve()
    if UPLOADS.resolve() not in path.parents or not path.is_file():
        raise HTTPException(404, "Imagem original não encontrada.")
    return FileResponse(path)


@app.post("/api/documents/{document_id}/cancel")
def cancel_document(document_id: int):
    with database() as con:
        row = con.execute("SELECT status FROM documents WHERE id=?", (document_id,)).fetchone()
        if not row:
            raise HTTPException(404, "Documento não encontrado.")
        if row["status"] == "confirmed":
            raise HTTPException(409, "Documento já vinculado a um registro e não pode ser cancelado.")
        con.execute("UPDATE documents SET status='cancelled' WHERE id=?", (document_id,))
        _audit(con, "document", document_id, "cancelled")
    return {"ok": True}


@app.post("/api/reports")
def create_report(report: Report):
    movement_date = _normalize_date(report.movement_date)
    deposit_date = _normalize_date(report.deposit_date)
    normalized_tickets: list[tuple[Ticket, str]] = []
    seen = set()
    for ticket in report.tickets:
        number = _ticket_number(ticket.ticket_number)
        if not number:
            raise HTTPException(422, "Cada bilhete precisa conter ao menos um número.")
        if ticket.movement_type not in ALLOWED_MOVEMENTS and ticket.movement_type != "Não classificado":
            raise HTTPException(422, f"Tipo de movimentação inválido: {ticket.movement_type}.")
        key = (number, ticket.movement_type)
        if key in seen:
            raise HTTPException(409, f"Bilhete {number} duplicado nesta lista.")
        seen.add(key)
        normalized_tickets.append((ticket, number))

    now = datetime.now().isoformat(timespec="seconds")
    values = report.model_dump(exclude={"tickets", "other_totals"})
    values["raw_ocr"] = None
    values["movement_date"] = movement_date
    values["deposit_date"] = deposit_date
    values["other_totals_json"] = json.dumps(report.other_totals, ensure_ascii=False)
    columns = list(values)
    with database() as con:
        if report.agency_name:
            agency_name = report.agency_name.strip()
            con.execute("INSERT OR IGNORE INTO agencies(name,created_at) VALUES(?,?)", (agency_name, datetime.now().isoformat(timespec="seconds")))
            agency = con.execute("SELECT id FROM agencies WHERE name=?", (agency_name,)).fetchone()
            values["agency_name"] = agency_name
            values["agency_id"] = agency["id"]
        else:
            values["agency_id"] = None
        columns = list(values)
        if report.source_image:
            document = con.execute("SELECT id,status FROM documents WHERE filename=?", (Path(report.source_image).name,)).fetchone()
            if not document:
                raise HTTPException(422, "A imagem enviada não corresponde a um documento processado neste servidor.")
            if document["status"] != "pending_review":
                raise HTTPException(409, "Este documento já foi confirmado ou cancelado.")
        else:
            document = None
        duplicate_tickets = []
        for ticket, number in normalized_tickets:
            previous = con.execute("""SELECT t.movement_type,r.id report_id,r.movement_date,t.document_id
                FROM ticket_movements t JOIN cash_reports r ON r.id=t.report_id
                WHERE t.ticket_number=? ORDER BY t.id DESC LIMIT 5""", (number,)).fetchall()
            if previous:
                duplicate_tickets.append({"ticket_number": number, "previous_records": [dict(row) for row in previous]})
            previous_docs = con.execute("""SELECT td.movement_type,NULL AS report_id,d.operation_date AS movement_date,td.document_id
                FROM document_ticket_movements td JOIN documents d ON d.id=td.document_id
                WHERE td.ticket_number=? ORDER BY td.id DESC LIMIT 5""", (number,)).fetchall()
            if previous_docs:
                duplicate_tickets.append({"ticket_number": number, "previous_records": [dict(row) for row in previous_docs]})
        cur = con.execute(
            f"INSERT INTO cash_reports ({','.join(columns)},created_at) VALUES ({','.join('?' for _ in columns)},?)",
            tuple(values[column] for column in columns) + (now,),
        )
        report_id = cur.lastrowid
        for ticket, number in normalized_tickets:
            con.execute("""INSERT INTO ticket_movements
                (report_id,ticket_number,movement_type,amount,related_ticket_number,document_id,observations,created_at)
                VALUES(?,?,?,?,?,?,?,?)""", (
                report_id, number, ticket.movement_type, ticket.amount,
                _ticket_number(ticket.related_ticket_number or "") or None,
                document["id"] if document else None, ticket.observations, now,
            ))
        if document:
            con.execute("UPDATE documents SET report_id=?,status='confirmed' WHERE id=?", (report_id, document["id"]))
            _record_human_review(con, document["id"], report.model_dump(mode="json"))
        if report.deposit_amount is not None:
            con.execute("""INSERT INTO deposits(report_id,document_id,deposit_date,amount,notes,created_at)
                VALUES(?,?,?,?,?,?)""", (report_id, None, deposit_date, report.deposit_amount, report.deposit_notes, now))
        _audit(con, "cash_report", report_id, "created", {"ticket_count": len(normalized_tickets)})
    return {"ok": True, "id": report_id, "possible_duplicate_tickets": duplicate_tickets}


@app.get("/api/reports")
def list_reports(start_date: str | None = None, end_date: str | None = None):
    where, params = [], []
    if start_date:
        where.append("movement_date>=?"); params.append(_normalize_date(start_date))
    if end_date:
        where.append("movement_date<=?"); params.append(_normalize_date(end_date))
    sql = "SELECT * FROM cash_reports"
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY movement_date DESC,id DESC"
    with database() as con:
        rows = con.execute(sql, params).fetchall()
    result = []
    for row in rows:
        item = dict(row)
        item.pop("raw_ocr", None)
        item["other_totals"] = json.loads(item.pop("other_totals_json", "{}") or "{}")
        result.append(item)
    return result


@app.post("/api/deposits")
def create_deposit(deposit: Deposit):
    now = datetime.now().isoformat(timespec="seconds")
    deposit_date = _normalize_date(deposit.deposit_date)
    with database() as con:
        if deposit.report_id and not con.execute("SELECT 1 FROM cash_reports WHERE id=?", (deposit.report_id,)).fetchone():
            raise HTTPException(404, "Fechamento de caixa não encontrado.")
        if deposit.document_id:
            doc = con.execute("SELECT id,document_type FROM documents WHERE id=?", (deposit.document_id,)).fetchone()
            if not doc:
                raise HTTPException(404, "Documento não encontrado.")
            if doc["document_type"] != "deposit_receipt":
                raise HTTPException(422, "O documento selecionado não foi identificado como comprovante de depósito.")
            state = con.execute("SELECT status FROM documents WHERE id=?", (deposit.document_id,)).fetchone()
            if state["status"] != "pending_review":
                raise HTTPException(409, "Este documento já foi confirmado ou cancelado.")
        cur = con.execute("""INSERT INTO deposits
            (report_id,document_id,bank,deposit_date,deposit_time,amount,authentication_number,operation_id,agency_account,cash_note_count,notes,created_at)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""", (
            deposit.report_id, deposit.document_id, deposit.bank, deposit_date, deposit.deposit_time,
            deposit.amount, deposit.authentication_number, deposit.operation_id, deposit.agency_account,
            deposit.cash_note_count, deposit.notes, now,
        ))
        if deposit.document_id:
            con.execute("UPDATE documents SET report_id=?,status='confirmed' WHERE id=?", (deposit.report_id, deposit.document_id))
            _record_human_review(con, deposit.document_id, deposit.model_dump(mode="json"))
        _audit(con, "deposit", cur.lastrowid, "created", {"report_id": deposit.report_id})
    return {"ok": True, "id": cur.lastrowid}


@app.get("/api/deposits")
def list_deposits(status: str | None = None):
    query = """SELECT d.id,d.report_id,d.document_id,d.bank,d.deposit_date,d.deposit_time,d.amount,
        d.cash_note_count,d.notes,d.created_at,r.movement_date,r.amount_to_deposit,
        CASE WHEN r.id IS NULL THEN NULL ELSE COALESCE(t.report_deposited_total,0) END AS report_deposited_total,
        CASE WHEN r.id IS NULL THEN 'sem vínculo'
             WHEN r.amount_to_deposit IS NULL THEN 'sem valor previsto'
             WHEN ABS(COALESCE(t.report_deposited_total,0)-r.amount_to_deposit)<0.005 THEN 'conferido'
             ELSE 'divergente' END AS reconciliation_status,
        CASE WHEN r.id IS NULL OR r.amount_to_deposit IS NULL THEN NULL ELSE ROUND(COALESCE(t.report_deposited_total,0)-r.amount_to_deposit,2) END AS difference
        FROM deposits d LEFT JOIN cash_reports r ON r.id=d.report_id
        LEFT JOIN (SELECT report_id,SUM(amount) report_deposited_total FROM deposits
                   WHERE report_id IS NOT NULL GROUP BY report_id) t ON t.report_id=d.report_id"""
    with database() as con:
        rows = [dict(row) for row in con.execute(query + " ORDER BY d.deposit_date DESC,d.id DESC").fetchall()]
    if status:
        rows = [row for row in rows if row["reconciliation_status"] == status]
    return rows


@app.get("/api/dashboard")
def dashboard(start_date: str | None = None, end_date: str | None = None,
              deposit_status: str | None = None, movement_type: str | None = None):
    if movement_type and movement_type not in ALLOWED_MOVEMENTS:
        raise HTTPException(422, "Tipo de movimentação inválido.")
    where, params = [], []
    if start_date:
        where.append("movement_date>=?"); params.append(_normalize_date(start_date))
    if end_date:
        where.append("movement_date<=?"); params.append(_normalize_date(end_date))
    condition = " WHERE " + " AND ".join(where) if where else ""
    with database() as con:
        totals = dict(con.execute(f"""SELECT COUNT(*) AS reports,
            COALESCE(SUM(cash),0) cash,COALESCE(SUM(credit),0) credit,COALESCE(SUM(debit),0) debit,
            COALESCE(SUM(pix),0) pix,COALESCE(SUM(card_total),0) card_total,
            COALESCE(SUM(total_sales),0) total_sales,COALESCE(SUM(amount_to_deposit),0) expected_deposits,
            COALESCE(SUM(tickets_returned_count),0) tickets_returned,
            COALESCE(SUM(tickets_exchanged_count),0) tickets_exchanged,
            COALESCE(SUM(tickets_rescheduled_count),0) tickets_rescheduled,
            COALESCE(SUM(courtesies_count),0) courtesies
            FROM cash_reports{condition}""", params).fetchone())
        dep_query = """SELECT d.amount,r.amount_to_deposit,d.report_id,
            CASE WHEN d.report_id IS NULL THEN d.amount ELSE COALESCE(t.report_deposited_total,0) END AS reconciled_amount
            FROM deposits d LEFT JOIN cash_reports r ON r.id=d.report_id
            LEFT JOIN (SELECT report_id,SUM(amount) report_deposited_total FROM deposits
                       WHERE report_id IS NOT NULL GROUP BY report_id) t ON t.report_id=d.report_id"""
        deposits = [dict(row) for row in con.execute(dep_query).fetchall()]
        ticket_filter = ""
        if where:
            ticket_filter = " AND " + " AND ".join(f"r.{clause}" for clause in where)
        if movement_type:
            ticket_filter += " AND t.movement_type=?"
        ticket_count = con.execute("""SELECT COUNT(*) FROM ticket_movements t
            JOIN cash_reports r ON r.id=t.report_id WHERE 1=1""" + ticket_filter,
            params + ([movement_type] if movement_type else [])).fetchone()[0]
        document_ticket_filter = ""
        document_params = []
        if start_date:
            document_ticket_filter += " AND d.operation_date>=?"; document_params.append(_normalize_date(start_date))
        if end_date:
            document_ticket_filter += " AND d.operation_date<=?"; document_params.append(_normalize_date(end_date))
        if movement_type:
            document_ticket_filter += " AND t.movement_type=?"; document_params.append(movement_type)
        ticket_count += con.execute("""SELECT COUNT(*) FROM document_ticket_movements t
            JOIN documents d ON d.id=t.document_id WHERE 1=1""" + document_ticket_filter, document_params).fetchone()[0]
    if start_date or end_date:
        lower = _normalize_date(start_date) if start_date else None
        upper = _normalize_date(end_date) if end_date else None
        deposits = [row for row in deposits if row["deposit_date"] and
                    (lower is None or row["deposit_date"] >= lower) and
                    (upper is None or row["deposit_date"] <= upper)]
    if deposit_status:
        deposits = [row for row in deposits if
                    (deposit_status == "sem valor previsto" and row["report_id"] is not None and row["amount_to_deposit"] is None) or
                    (deposit_status == "sem vínculo" and row["report_id"] is None) or
                    (deposit_status == "conferido" and row["report_id"] is not None and row["amount_to_deposit"] is not None and abs(row["reconciled_amount"]-row["amount_to_deposit"]) < .005) or
                    (deposit_status == "divergente" and row["report_id"] is not None and row["amount_to_deposit"] is not None and abs(row["reconciled_amount"]-row["amount_to_deposit"]) >= .005)]
    with database() as con:
        pending_query = "SELECT COUNT(*) FROM cash_reports r WHERE r.amount_to_deposit>0 AND NOT EXISTS(SELECT 1 FROM deposits d WHERE d.report_id=r.id)"
        pending_params = []
        if start_date:
            pending_query += " AND r.movement_date>=?"; pending_params.append(_normalize_date(start_date))
        if end_date:
            pending_query += " AND r.movement_date<=?"; pending_params.append(_normalize_date(end_date))
        pending_reports = con.execute(pending_query, pending_params).fetchone()[0]
    unlinked = sum(1 for row in deposits if row["report_id"] is None)
    pending = pending_reports + unlinked
    if deposit_status == "pendente":
        pending = pending_reports
        deposits = []
    elif deposit_status == "sem vínculo":
        pending = unlinked
    elif deposit_status:
        pending = 0
    divergent = len({row["report_id"] for row in deposits if row["report_id"] is not None and row["amount_to_deposit"] is not None and abs(row["reconciled_amount"] - row["amount_to_deposit"]) >= .005})
    matched_total = sum(row["amount"] for row in deposits)
    if movement_type:
        metric = {"Devolvido":"tickets_returned", "Trocado":"tickets_exchanged",
                  "Remarcado":"tickets_rescheduled", "Cortesia emitida":"courtesies",
                  "Cortesia devolvida":"courtesies"}.get(movement_type)
        for key in ("tickets_returned", "tickets_exchanged", "tickets_rescheduled", "courtesies"):
            if key != metric:
                totals[key] = 0
    totals.update({"deposited_total": matched_total, "pending_deposits": pending,
                   "divergent_deposits": divergent, "ticket_movements": ticket_count})
    return totals


@app.get("/api/reports/monthly")
def monthly_reports(year: int | None = None):
    if year is not None and not 2000 <= year <= 2200:
        raise HTTPException(422, "Ano fora do intervalo permitido.")
    with database() as con:
        optional_year_filter = "?::text IS NULL" if db.using_postgres() else "? IS NULL"
        query = f"""SELECT substr(movement_date,1,7) AS month,COUNT(*) AS report_count,
            SUM(cash) cash,SUM(credit) credit,SUM(debit) debit,SUM(pix) pix,
            SUM(card_total) card_total,SUM(total_sales) total_sales,
            SUM(amount_to_deposit) amount_to_deposit
            FROM cash_reports WHERE ({optional_year_filter} OR substr(movement_date,1,4)=?)
            GROUP BY substr(movement_date,1,7) ORDER BY month DESC"""
        rows = con.execute(query, (year, str(year) if year else None)).fetchall()
    return [dict(row) for row in rows]


@app.get("/api/reports/{report_id:int}")
def get_report(report_id: int):
    with database() as con:
        row = con.execute("SELECT * FROM cash_reports WHERE id=?", (report_id,)).fetchone()
        if not row:
            raise HTTPException(404, "Fechamento não encontrado.")
        result = dict(row)
        tickets = con.execute("""SELECT ticket_number,movement_type,amount,related_ticket_number,observations
            FROM ticket_movements WHERE report_id=? ORDER BY id""", (report_id,)).fetchall()
    result["other_totals"] = json.loads(result.pop("other_totals_json", "{}") or "{}")
    result["tickets"] = [dict(ticket) for ticket in tickets]
    return result


@app.put("/api/reports/{report_id:int}")
def update_report(report_id: int, report: Report):
    provided = report.model_fields_set
    fields = report.model_dump(exclude_unset=True, exclude={"tickets", "other_totals", "raw_ocr"})
    if "movement_date" in fields:
        fields["movement_date"] = _normalize_date(fields["movement_date"])
    if "deposit_date" in fields:
        fields["deposit_date"] = _normalize_date(fields["deposit_date"])
    now = datetime.now().isoformat(timespec="seconds")
    with database() as con:
        if not con.execute("SELECT id FROM cash_reports WHERE id=?", (report_id,)).fetchone():
            raise HTTPException(404, "Fechamento não encontrado.")
        if "agency_name" in fields:
            agency_name = (fields["agency_name"] or "").strip()
            if agency_name:
                con.execute("INSERT OR IGNORE INTO agencies(name,created_at) VALUES(?,?)", (agency_name, now))
                agency = con.execute("SELECT id FROM agencies WHERE name=?", (agency_name,)).fetchone()
                fields["agency_name"] = agency_name
                fields["agency_id"] = agency["id"]
            else:
                fields["agency_id"] = None
        if "other_totals" in provided:
            fields["other_totals_json"] = json.dumps(report.other_totals, ensure_ascii=False)
        if fields:
            assignments = ",".join(f'"{name}"=?' for name in fields)
            con.execute(f"UPDATE cash_reports SET {assignments} WHERE id=?", (*fields.values(), report_id))
        if "tickets" in provided:
            seen = set()
            normalized = []
            for ticket in report.tickets:
                number = _ticket_number(ticket.ticket_number)
                if not number:
                    raise HTTPException(422, "Cada bilhete precisa conter ao menos um número.")
                if ticket.movement_type not in ALLOWED_MOVEMENTS and ticket.movement_type != "Não classificado":
                    raise HTTPException(422, f"Tipo de movimentação inválido: {ticket.movement_type}.")
                if (number, ticket.movement_type) in seen:
                    raise HTTPException(409, f"Bilhete {number} duplicado nesta lista.")
                seen.add((number, ticket.movement_type))
                normalized.append((ticket, number))
            con.execute("DELETE FROM ticket_movements WHERE report_id=?", (report_id,))
            for ticket, number in normalized:
                con.execute("""INSERT INTO ticket_movements
                    (report_id,ticket_number,movement_type,amount,related_ticket_number,observations,created_at)
                    VALUES(?,?,?,?,?,?,?)""", (report_id, number, ticket.movement_type,
                    ticket.amount, _ticket_number(ticket.related_ticket_number or "") or None,
                    ticket.observations, now))
        _audit(con, "cash_report", report_id, "updated", {"fields": sorted(fields), "tickets_updated": "tickets" in provided})
    return {"ok": True, "id": report_id}


@app.delete("/api/reports/{report_id:int}")
def delete_report(report_id: int):
    with database() as con:
        if not con.execute("SELECT id FROM cash_reports WHERE id=?", (report_id,)).fetchone():
            raise HTTPException(404, "Fechamento não encontrado.")
        _audit(con, "cash_report", report_id, "deleted")
        con.execute("DELETE FROM ticket_movements WHERE report_id=?", (report_id,))
        con.execute("UPDATE deposits SET report_id=NULL WHERE report_id=?", (report_id,))
        con.execute("UPDATE documents SET report_id=NULL WHERE report_id=?", (report_id,))
        con.execute("DELETE FROM cash_reports WHERE id=?", (report_id,))
    return {"ok": True, "id": report_id}


def _ticket_movements(start_date: str | None = None, end_date: str | None = None):
    clauses, params = [], []
    if start_date:
        clauses.append("movement_date>=?"); params.append(_normalize_date(start_date))
    if end_date:
        clauses.append("movement_date<=?"); params.append(_normalize_date(end_date))
    condition = " WHERE " + " AND ".join(clauses) if clauses else ""
    with database() as con:
        rows = con.execute(f"""SELECT * FROM (
            SELECT t.ticket_number,r.movement_date,t.movement_type,t.amount,t.related_ticket_number,
                   t.observations,r.id report_id,t.document_id,d.filename document_filename
            FROM ticket_movements t JOIN cash_reports r ON r.id=t.report_id
            LEFT JOIN documents d ON d.id=t.document_id
            UNION ALL
            SELECT t.ticket_number,d.operation_date movement_date,t.movement_type,t.amount,t.related_ticket_number,
                   t.observations,NULL report_id,t.document_id,d.filename document_filename
            FROM document_ticket_movements t JOIN documents d ON d.id=t.document_id
        ){condition} ORDER BY movement_date DESC,ticket_number""", params).fetchall()
    return [dict(row) for row in rows]


@app.get("/api/tickets/export.csv")
def export_tickets_csv(start_date: str | None = None, end_date: str | None = None):
    output = __import__("io").StringIO()
    fields = ["ticket_number", "movement_date", "movement_type", "amount", "related_ticket_number", "report_id", "document_id", "document_filename", "observations"]
    writer = csv.DictWriter(output, fieldnames=fields, extrasaction="ignore", delimiter=";")
    writer.writeheader()
    writer.writerows(_ticket_movements(start_date, end_date))
    return Response(content="\ufeff" + output.getvalue(), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": "attachment; filename=relatorio_bilhetes.csv"})


@app.get("/api/tickets/{number}")
def find_ticket(number: str):
    number = _ticket_number(number)
    if not number:
        raise HTTPException(422, "Informe o número do bilhete.")
    return [row for row in _ticket_movements() if row["ticket_number"] == number]


@app.post("/api/ticket-documents")
def confirm_ticket_document(payload: TicketDocument):
    operation_date = _normalize_date(payload.operation_date)
    now = datetime.now().isoformat(timespec="seconds")
    with database() as con:
        doc = con.execute("SELECT id,document_type,status FROM documents WHERE id=?", (payload.document_id,)).fetchone()
        if not doc:
            raise HTTPException(404, "Documento não encontrado.")
        if doc["status"] != "pending_review":
            raise HTTPException(409, "Este documento já foi confirmado ou cancelado.")
        type_movements = {
            "returned_tickets": "Devolvido", "exchanged_tickets": "Trocado",
            "rescheduled_tickets": "Remarcado", "courtesies": "Cortesia emitida",
        }
        default_type = type_movements.get(doc["document_type"])
        if not default_type and not payload.movement_type:
            raise HTTPException(422, "Informe o tipo de movimentação dos bilhetes.")
        duplicates, seen = [], set()
        normalized = []
        for ticket in payload.tickets:
            number = _ticket_number(ticket.ticket_number)
            movement = ticket.movement_type or payload.movement_type or default_type
            if not number:
                raise HTTPException(422, "Cada bilhete precisa conter ao menos um número.")
            if movement not in ALLOWED_MOVEMENTS:
                raise HTTPException(422, f"Tipo de movimentação inválido: {movement}.")
            if (number, movement) in seen:
                raise HTTPException(409, f"Bilhete {number} repetido no mesmo documento.")
            seen.add((number, movement))
            prior = con.execute("""SELECT movement_type,document_id FROM document_ticket_movements
                WHERE ticket_number=? ORDER BY id DESC LIMIT 5""", (number,)).fetchall()
            prior_reports = con.execute("""SELECT movement_type,report_id FROM ticket_movements
                WHERE ticket_number=? ORDER BY id DESC LIMIT 5""", (number,)).fetchall()
            if prior or prior_reports:
                duplicates.append({"ticket_number":number,"previous_records":[dict(r) for r in [*prior,*prior_reports]]})
            normalized.append((ticket, number, movement))
        for ticket, number, movement in normalized:
            con.execute("""INSERT INTO document_ticket_movements
                (document_id,ticket_number,movement_type,amount,related_ticket_number,observations,created_at)
                VALUES(?,?,?,?,?,?,?)""", (
                payload.document_id, number, movement, ticket.amount,
                _ticket_number(ticket.related_ticket_number or "") or None,
                ticket.observations, now,
            ))
        con.execute("UPDATE documents SET status='confirmed',operation_date=? WHERE id=?", (operation_date, payload.document_id))
        _record_human_review(con, payload.document_id, {
            "operation_date": operation_date,
            "tickets": [ticket.model_dump(mode="json") for ticket, _, _ in normalized],
        })
        _audit(con, "document", payload.document_id, "tickets_confirmed", {"count":len(normalized)})
    return {"ok":True,"document_id":payload.document_id,"ticket_count":len(normalized),"possible_duplicates":duplicates}


@app.get("/api/agencies")
def list_agencies():
    with database() as con:
        return [dict(row) for row in con.execute("SELECT id,name,code FROM agencies ORDER BY name").fetchall()]


@app.get("/api/reports/export.csv")
def export_csv(start_date: str | None = None, end_date: str | None = None):
    import io
    rows = list_reports(start_date, end_date)
    fields = ["id", "movement_date", "agency_name", "cash", "credit", "debit", "pix", "card_total",
              "total_sales", "amount_to_deposit", "deposit_amount", "tickets_sold_count",
              "tickets_returned_count", "tickets_exchanged_count", "tickets_rescheduled_count", "courtesies_count"]
    output = io.StringIO()
    writer = csv.DictWriter(output, fieldnames=fields, extrasaction="ignore", delimiter=";")
    writer.writeheader()
    for row in rows:
        writer.writerow(row)
    return Response(content="\ufeff" + output.getvalue(), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": "attachment; filename=relatorio_caixa.csv"})


@app.get("/api/reports/export.xlsx")
def export_xlsx(start_date: str | None = None, end_date: str | None = None):
    from io import BytesIO
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill

    rows = list_reports(start_date, end_date)
    fields = ["id", "movement_date", "agency_name", "cash", "credit", "debit", "pix", "card_total",
              "total_sales", "amount_to_deposit", "deposit_amount", "tickets_sold_count",
              "tickets_returned_count", "tickets_exchanged_count", "tickets_rescheduled_count", "courtesies_count"]
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Fechamentos"
    sheet.append(fields)
    for cell in sheet[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="18394C")
    for row in rows:
        sheet.append([row.get(key) for key in fields])
    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = sheet.dimensions
    for column in sheet.columns:
        letter = column[0].column_letter
        sheet.column_dimensions[letter].width = min(max(max(len(str(c.value or "")) for c in column) + 2, 12), 32)
    for row in sheet.iter_rows(min_row=2):
        for cell in row:
            if cell.column in (4, 5, 6, 7, 8, 9, 10, 11):
                cell.number_format = '"R$" #,##0.00'
    ticket_sheet = workbook.create_sheet("Bilhetes")
    ticket_fields = ["ticket_number", "movement_date", "movement_type", "amount", "related_ticket_number", "report_id", "document_filename"]
    ticket_sheet.append(ticket_fields)
    for cell in ticket_sheet[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="18394C")
    for row in _ticket_movements(start_date, end_date):
        ticket_sheet.append([row.get(key) for key in ticket_fields])
    ticket_sheet.freeze_panes = "A2"
    ticket_sheet.auto_filter.ref = ticket_sheet.dimensions
    output = BytesIO()
    workbook.save(output)
    output.seek(0)
    return Response(content=output.getvalue(), media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": "attachment; filename=relatorio_caixa.xlsx"})


@app.post("/api/backup")
def create_backup():
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    with closing(sqlite3.connect(":memory:")) as snapshot:
        if db.using_postgres():
            db.export_sqlite_snapshot(snapshot)
        else:
            with database() as source:
                source.backup(snapshot)
        database_bytes = snapshot.serialize()
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("controle_caixa.db", database_bytes)
        # Include previously stored local files only when they already exist.
        if UPLOADS.is_dir():
            for path in UPLOADS.rglob("*"):
                if path.is_file() and not path.is_symlink():
                    archive.write(path, Path("uploads") / path.relative_to(UPLOADS))
    return Response(output.getvalue(), media_type="application/zip",
                    headers={"Content-Disposition": f"attachment; filename=controle_caixa_{stamp}.zip"})


@app.get("/api/health")
def health():
    with database() as con:
        con.execute("SELECT 1").fetchone()
    reader = os.getenv("DOCUMENT_READER", "gemini").strip().lower()
    return {"ok": True, "database": "PostgreSQL" if db.using_postgres() else DB.name,
            "python_version": f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}",
            "supported_python": ["3.13"], "tesseract_available": tesseract_available(),
            "document_reader": reader,
            "free_ai_configured": bool(os.getenv("GEMINI_API_KEY", "").strip()) if reader == "gemini" else False}
