import os
import sys
from pathlib import Path

# Set before server.app is imported: it reads these at import time.
os.environ.setdefault("GEMINI_API_KEY", "test-key-not-used")
os.environ["KB_ALLOWED_HOSTS"] = "testserver,127.0.0.1,localhost"
os.environ["KB_MODEL_CHECK"] = "0"
os.environ.pop("KB_API_DOCS", None)

REPO = Path(__file__).resolve().parent.parent
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))
