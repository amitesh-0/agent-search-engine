import os
from pathlib import Path

PORT = int(os.environ.get("PORT", "8787"))
ORIGIN = f"http://127.0.0.1:{PORT}"
MAX_PAGE_BYTES = 8 * 1024 * 1024
MAX_PDF_BYTES = 12 * 1024 * 1024
BASE_DIR = Path(__file__).resolve().parent.parent


class EngineError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message
