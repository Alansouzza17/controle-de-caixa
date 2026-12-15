"""Copy SQLite records into an empty PostgreSQL database without modifying SQLite."""
from __future__ import annotations

import os
import sqlite3
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parents[1] / ".env")

import database

TABLES = ("agencies", "cash_reports", "documents", "ticket_movements",
          "document_ticket_movements", "deposits", "ocr_processings", "audit_log")


def upload_images(source_path: Path) -> int:
    api_url = os.getenv("MIGRATION_API_URL", "").strip().rstrip("/")
    token = os.getenv("APP_ACCESS_TOKEN", "").strip()
    if not api_url or not token:
        raise RuntimeError("Defina MIGRATION_API_URL e APP_ACCESS_TOKEN para copiar as imagens.")
    upload_dir = source_path.parent / "uploads"
    copied = 0
    for image in sorted(upload_dir.glob("*")):
        if not image.is_file():
            continue
        endpoint = api_url + "/api/migration/images/" + urllib.parse.quote(image.name, safe="")
        request = urllib.request.Request(endpoint, data=image.read_bytes(), method="POST", headers={
            "Authorization": f"Bearer {token}", "Content-Type": "application/octet-stream",
        })
        with urllib.request.urlopen(request, timeout=60) as response:
            if response.status != 200:
                raise RuntimeError(f"Falha ao transferir {image.name}: HTTP {response.status}")
        copied += 1
    return copied


def migrate(source_path: Path) -> dict[str, int]:
    if not os.getenv("DATABASE_URL", "").strip():
        raise RuntimeError("Defina DATABASE_URL para o PostgreSQL de destino.")
    if not os.getenv("MIGRATION_API_URL", "").strip() or not os.getenv("APP_ACCESS_TOKEN", "").strip():
        raise RuntimeError("Defina MIGRATION_API_URL e APP_ACCESS_TOKEN para transferir as imagens.")
    if not source_path.is_file():
        raise FileNotFoundError(f"Banco SQLite não encontrado: {source_path}")
    if not (source_path.parent / "uploads").is_dir():
        raise FileNotFoundError(f"Pasta de imagens não encontrada: {source_path.parent / 'uploads'}")

    database.init_db()
    counts: dict[str, int] = {}
    with sqlite3.connect(source_path) as source, database.database() as target:
        source.row_factory = sqlite3.Row
        present = {row[0] for row in source.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        for table in TABLES:
            target_count = target.execute(f'SELECT COUNT(*) AS count FROM "{table}"').fetchone()["count"]
            if target_count:
                raise RuntimeError(f"Tabela PostgreSQL {table} já contém dados; a migração exige destino vazio.")

        for table in TABLES:
            if table not in present:
                counts[table] = 0
                continue
            source_columns = [row[1] for row in source.execute(f'PRAGMA table_info("{table}")')]
            target_columns = [row["column_name"] for row in target.execute(
                "SELECT column_name FROM information_schema.columns WHERE table_schema=current_schema() AND table_name=? ORDER BY ordinal_position",
                (table,),
            ).fetchall()]
            columns = [name for name in source_columns if name in target_columns]
            quoted_columns = ",".join('"' + name + '"' for name in columns)
            rows = source.execute(f'SELECT {quoted_columns} FROM "{table}"').fetchall()
            for row in rows:
                marks = ",".join("?" for _ in columns)
                target.execute(f'INSERT INTO "{table}" ({quoted_columns}) VALUES ({marks})',
                               tuple(row[name] for name in columns))
            counts[table] = len(rows)

        for table in TABLES:
            target.execute(f"SELECT setval(pg_get_serial_sequence(?, 'id'), COALESCE(MAX(id), 1), COUNT(*) > 0) FROM \"{table}\"", (table,))
    return counts


if __name__ == "__main__":
    args = [arg for arg in sys.argv[1:] if arg != "--images-only"]
    db_file = Path(args[0]) if args else database.DB_PATH
    if "--images-only" in sys.argv[1:]:
        print(f"Imagens transferidas: {upload_images(db_file)}")
    else:
        result = migrate(db_file)
        for table, count in result.items():
            print(f"{table}: {count} registros copiados")
        print("Migração dos registros concluída. O SQLite original foi preservado.")
        print(f"Imagens transferidas: {upload_images(db_file)}")
