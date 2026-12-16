import os

from fastapi.staticfiles import StaticFiles

from backend.main import app

if os.environ.get("VERCEL") == "1":
    app.mount("/", StaticFiles(directory="dist", html=True), name="frontend")