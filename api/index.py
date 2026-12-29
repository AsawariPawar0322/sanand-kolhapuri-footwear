import os
import sys

# Ensure repository root is on sys.path so backend.app imports cleanly on Vercel
_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from backend.app.main import app  # noqa: E402, F401
