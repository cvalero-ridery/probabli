"""
resume_token.py — Atomic file-backed resume token store.

Identical in design to ridery-apolo's ResumeTokenRepository.
Atomic write: temp file -> fsync -> rename (crash-safe).
"""

import json
import logging
import os
import tempfile
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)


class ResumeTokenRepository:
    def __init__(self, token_file: str) -> None:
        self._path = Path(token_file)
        self._path.parent.mkdir(parents=True, exist_ok=True)

    def save(self, token: dict) -> None:
        data = json.dumps(token)
        dir_ = self._path.parent
        try:
            fd, tmp_path = tempfile.mkstemp(dir=dir_, suffix=".tmp")
            try:
                with os.fdopen(fd, "w") as fh:
                    fh.write(data)
                    fh.flush()
                    os.fsync(fh.fileno())
                os.replace(tmp_path, self._path)
            except Exception:
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass
                raise
        except Exception as exc:
            logger.error("Failed to persist resume token: %s", exc)
            raise

    def load(self) -> Optional[dict]:
        if not self._path.exists():
            logger.info("No resume token found — starting from now.")
            return None
        try:
            with open(self._path) as fh:
                token = json.load(fh)
            logger.info("Loaded resume token from %s", self._path)
            return token
        except Exception as exc:
            logger.warning("Could not read resume token: %s — starting fresh.", exc)
            return None
