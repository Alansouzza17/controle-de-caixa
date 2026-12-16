"""Copy SQLite records into an empty PostgreSQL database without modifying SQLite."""
from __future__ import annotations

import os
import sqlite3
import sys
from datetime import datetime
from pathlib import Path
import tempfile
import zipfile

from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parents[1] / ".env")

import database

TABLES = ("agencies", "cash_reports", "documents", "ticket_movements",
          "document_ticket_movements", "deposits", "ocr_processings", "audit_log")


def create_backup(source_path: Path) -> Path:
    backup_dir = source_path.parent / "backups"
    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    destination = backup_dir / f"controle-caixa-pre-migracao-{stamp}.zip"
    with tempfile.TemporaryDirectory() as temp_dir:
        snapshot = Path(temp_dir) / "controle_caixa.db"
        with sqlite3.connect(source_path) as source, sqlite3.connect(snapshot) as backup:
            source.backup(backup)
        with zipfile.ZipFile(destination, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.write(snapshot, "controle_caixa.db")
            upload_dir = source_path.parent / "uploads"
            if upload_dir.is_dir():
                for image in upload_dir.rglob("*"):
                    if image.is_file():
                        archive.write(image, Path("uploads") / image.relative_to(upload_dir))
    print(f"Backup SQLite criado: {destination}")
    return destination


def migrate(source_path: Path) -> dict[str, int]:
    if not os.getenv("DATABASE_URL", "").strip():
        raise RuntimeError("Defina DATABASE_URL para o PostgreSQL de destino.")
    if not source_path.is_file():
        raise FileNotFoundError(f"Banco SQLite não encontrado: {source_path}")

    create_backup(source_path)
    database.init_db(legacy_data_migrations=False)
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
    args = list(sys.argv[1:])
    db_file = Path(args[0]) if args else database.DB_PATH
    result = migrate(db_file)
    for table, count in result.items():
        print(f"{table}: {count} registros copiados")
    print("Migração dos registros concluída. O SQLite e a pasta uploads locais foram preservados; imagens não foram enviadas ao serviço online.")
