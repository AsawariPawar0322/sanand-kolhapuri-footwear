import atexit
import os
import sys
import tempfile

# Ensure project root and backend dir are in python path for all tests
project_root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
backend_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))

if project_root not in sys.path:
    sys.path.insert(0, project_root)
if backend_dir not in sys.path:
    sys.path.insert(0, backend_dir)

# Isolate pytest runs onto a fresh temporary SQLite database so live artisanos.db is never mutated
_test_db_fd, _test_db_path = tempfile.mkstemp(prefix="artisanos_test_", suffix=".db")
os.close(_test_db_fd)
os.environ["DATABASE_URL"] = "sqlite:///" + _test_db_path.replace("\\", "/")
os.environ["ENVIRONMENT"] = "development"
os.environ["DEMO_MODE"] = "true"

def _cleanup_test_db():
    try:
        if os.path.exists(_test_db_path):
            os.remove(_test_db_path)
    except OSError:
        pass

atexit.register(_cleanup_test_db)
