from __future__ import annotations

import shutil
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator


TEST_TMP = Path(__file__).resolve().parent / "_tmp"
TEST_TMP.mkdir(parents=True, exist_ok=True)


@contextmanager
def workspace_tempdir() -> Iterator[Path]:
    """A writable directory under the workspace (sandbox-friendly on Windows)."""
    path = TEST_TMP / f"case_{uuid.uuid4().hex[:12]}"
    path.mkdir(parents=True, exist_ok=False)
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)
