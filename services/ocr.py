"""Local image normalization and Tesseract OCR adapter."""
from __future__ import annotations

import io
import csv
import os
import re
import shutil
import subprocess
from pathlib import Path
from PIL import Image, ImageEnhance, ImageOps

MAX_IMAGE_PIXELS = 30_000_000
SUPPORTED_FORMATS = {"JPEG", "PNG", "WEBP"}
EXTENSIONS = {"JPEG": ".jpg", "PNG": ".png", "WEBP": ".webp"}


def normalize_image(content: bytes) -> tuple[Image.Image, str]:
    """Decode, validate, orient and improve contrast while preserving the original bytes."""
    with Image.open(io.BytesIO(content)) as source:
        if source.format not in SUPPORTED_FORMATS:
            raise ValueError("Formato inválido. Envie JPG, PNG ou WEBP.")
        if source.width * source.height > MAX_IMAGE_PIXELS:
            raise ValueError("A imagem excede o limite de 30 megapixels.")
        image_format = source.format
        image = ImageOps.exif_transpose(source).convert("RGB")
    image = ImageOps.autocontrast(image, cutoff=1)
    image = ImageEnhance.Sharpness(image).enhance(1.25)
    return image, image_format


def _tesseract_command() -> str | None:
    configured = os.environ.get("TESSERACT_CMD")
    candidates = [configured] if configured else []
    program_files = os.environ.get("ProgramFiles", r"C:\Program Files")
    local_app_data = os.environ.get("LOCALAPPDATA", "")
    candidates.extend([
        str(Path(program_files) / "Tesseract-OCR" / "tesseract.exe"),
        str(Path(local_app_data) / "Programs" / "Tesseract-OCR" / "tesseract.exe"),
    ])
    return (next((item for item in candidates if item and Path(item).is_file()), None)
            or shutil.which("tesseract"))


def run_tesseract(image: Image.Image) -> tuple[str, float | None]:
    """Run Tesseract through pipes so image data stays in memory."""
    command = _tesseract_command()
    if not command:
        raise FileNotFoundError("Tesseract não encontrado.")

    def png_bytes(value):
        with io.BytesIO() as buffer:
            value.save(buffer, format="PNG")
            return buffer.getvalue()

    try:
        orientation = subprocess.run([command, "stdin", "stdout", "--psm", "0"],
                                     input=png_bytes(image), capture_output=True, timeout=30, check=True)
        match = re.search(rb"Rotate:\s*(\d+)", orientation.stdout)
        degrees = int(match.group(1)) if match else 0
        if degrees in (90, 180, 270):
            image = image.rotate(-degrees, expand=True)
    except Exception:
        # OSD can fail on small receipts; continue with the camera's EXIF orientation.
        pass
    result = subprocess.run([command, "stdin", "stdout", "-l", "por", "tsv"],
                            input=png_bytes(image), capture_output=True, timeout=90, check=True)
    data = csv.DictReader(io.StringIO(result.stdout.decode("utf-8", "replace")), delimiter="\t")
    lines: dict[tuple[int, int, int], list[str]] = {}
    confidences = []
    for row in data:
        token = (row.get("text") or "").strip()
        if token:
            key = (row["block_num"], row["par_num"], row["line_num"])
            lines.setdefault(key, []).append(token)
        try:
            value = float(row.get("conf", ""))
            if value >= 0:
                confidences.append(value / 100)
        except (TypeError, ValueError):
            continue
    text = "\n".join(" ".join(words) for words in lines.values())
    return text, (sum(confidences) / len(confidences) if confidences else None)


def tesseract_available() -> bool:
    return _tesseract_command() is not None
