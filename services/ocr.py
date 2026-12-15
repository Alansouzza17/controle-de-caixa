"""Local image normalization and Tesseract OCR adapter."""
from __future__ import annotations

import io
import os
import shutil
from pathlib import Path
from PIL import Image, ImageEnhance, ImageOps

MAX_IMAGE_PIXELS = 30_000_000
SUPPORTED_FORMATS = {"JPEG", "PNG", "WEBP"}
EXTENSIONS = {"JPEG": ".jpg", "PNG": ".png", "WEBP": ".webp"}


def normalize_image(content: bytes) -> tuple[Image.Image, str]:
    """Decode, validate, orient and improve contrast while preserving the original bytes."""
    image = Image.open(io.BytesIO(content))
    if image.format not in SUPPORTED_FORMATS:
        raise ValueError("Formato inválido. Envie JPG, PNG ou WEBP.")
    if image.width * image.height > MAX_IMAGE_PIXELS:
        raise ValueError("A imagem excede o limite de 30 megapixels.")
    image_format = image.format
    image = ImageOps.exif_transpose(image).convert("RGB")
    image = ImageOps.autocontrast(image, cutoff=1)
    image = ImageEnhance.Sharpness(image).enhance(1.25)
    return image, image_format


def run_tesseract(image: Image.Image) -> tuple[str, float | None]:
    """Run local Tesseract Portuguese OCR and return mean word confidence if available."""
    import pytesseract
    from pytesseract import Output

    configured = os.environ.get("TESSERACT_CMD")
    candidates = [configured] if configured else []
    program_files = os.environ.get("ProgramFiles", r"C:\Program Files")
    local_app_data = os.environ.get("LOCALAPPDATA", "")
    candidates.extend([
        str(Path(program_files) / "Tesseract-OCR" / "tesseract.exe"),
        str(Path(local_app_data) / "Programs" / "Tesseract-OCR" / "tesseract.exe"),
    ])
    discovered = shutil.which("tesseract") or next((item for item in candidates if item and Path(item).is_file()), None)
    if discovered:
        pytesseract.pytesseract.tesseract_cmd = discovered

    try:
        orientation = pytesseract.image_to_osd(image, output_type=Output.DICT)
        degrees = int(orientation.get("rotate", 0) or 0)
        if degrees in (90, 180, 270):
            image = image.rotate(-degrees, expand=True)
    except Exception:
        # OSD can fail on small receipts; continue with the camera's EXIF orientation.
        pass
    data = pytesseract.image_to_data(image, lang="por", output_type=Output.DICT)
    lines: dict[tuple[int, int, int], list[str]] = {}
    confidences = []
    for index, raw in enumerate(data.get("conf", [])):
        token = data["text"][index].strip()
        if token:
            key = (data["block_num"][index], data["par_num"][index], data["line_num"][index])
            lines.setdefault(key, []).append(token)
        try:
            value = float(raw)
            if value >= 0:
                confidences.append(value / 100)
        except (TypeError, ValueError):
            continue
    text = "\n".join(" ".join(words) for words in lines.values())
    return text, (sum(confidences) / len(confidences) if confidences else None)


def tesseract_available() -> bool:
    configured = os.environ.get("TESSERACT_CMD")
    if configured and Path(configured).is_file():
        return True
    if shutil.which("tesseract"):
        return True
    program_files = os.environ.get("ProgramFiles", r"C:\Program Files")
    local_app_data = os.environ.get("LOCALAPPDATA", "")
    return any(((Path(program_files) / "Tesseract-OCR" / "tesseract.exe").is_file(),
                (Path(local_app_data) / "Programs" / "Tesseract-OCR" / "tesseract.exe").is_file()))
