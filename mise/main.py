"""Entry point: ``uvicorn mise.main:app``."""

from .app import create_app

app = create_app()
