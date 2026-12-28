import os
import sys
import uvicorn

# Ensure the project root and backend directory are in sys.path
backend_dir = os.path.dirname(os.path.abspath(__file__))
project_root = os.path.abspath(os.path.join(backend_dir, ".."))

if project_root not in sys.path:
    sys.path.insert(0, project_root)
if backend_dir not in sys.path:
    sys.path.insert(0, backend_dir)

from backend.app.main import app

if __name__ == "__main__":
    print("Starting ArtisanOS Full-Stack Backend Server on http://127.0.0.1:8000...")
    print("Frontend served at: http://127.0.0.1:8000/")
    print("API docs available at: http://127.0.0.1:8000/docs")
    uvicorn.run(app, host="127.0.0.1", port=8000, reload=False)
