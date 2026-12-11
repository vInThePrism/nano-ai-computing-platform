"""The main platform API plus the extension's training-jobs router.

cd extension/backend && uv run uvicorn miniai_ext.app:app --port 8000
"""

from __future__ import annotations

from fastapi import FastAPI

from miniai.api.app import create_app as create_base_app
from miniai.settings import Settings

from .training import router as training_router


def create_app(settings: Settings | None = None) -> FastAPI:
    app = create_base_app(settings)
    # Distributed training jobs on the lab pool (Kueue); needs a cluster at call time.
    app.include_router(training_router)
    return app


app = create_app()
