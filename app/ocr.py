from __future__ import annotations

import subprocess
from pathlib import Path

from .config import Settings
from .utils import clean_space


class OcrError(RuntimeError):
    pass


def _run_ocr_pass(script: Path, image_path: Path, width: int) -> str:
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    cmd = [
        "powershell.exe",
        "-NoProfile",
        "-Sta",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        str(script),
        "-ImagePath",
        str(image_path),
        "-TargetWidth",
        str(width),
    ]
    try:
        completed = subprocess.run(
            cmd,
            capture_output=True,
            timeout=75,
            creationflags=creationflags,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise OcrError("Распознавание изображения заняло слишком много времени.") from exc
    if completed.returncode != 0:
        stderr = completed.stderr.decode("utf-8", errors="replace").strip()
        raise OcrError(f"Windows OCR не смог обработать изображение: {stderr[-400:]}")
    output = completed.stdout.decode("utf-8-sig", errors="replace")
    return "\n".join(clean_space(line) for line in output.splitlines() if clean_space(line))


def recognize_image(settings: Settings, image_path: Path) -> list[str]:
    """Return two OCR passes (high resolution and native/near-native resolution)."""
    if not settings.ocr_script.exists():
        raise OcrError(f"Не найден OCR-скрипт: {settings.ocr_script}")
    high = _run_ocr_pass(settings.ocr_script, image_path, 1620)
    low = _run_ocr_pass(settings.ocr_script, image_path, 540)
    passes = [p for p in (high, low) if p.strip()]
    if not passes:
        raise OcrError("На изображении не распознан текст.")
    return passes
