"""FastAPI entrypoint for the coding assistant orchestrator."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Optional

from fastapi import FastAPI
from pydantic import BaseModel, Field

from orchestrator.model_client import OllamaClient, OllamaSettings
from orchestrator.orchestrator import RequestOrchestrator, UserRequest
from orchestrator.recovery import find_unfinished_requests


class RequestBody(BaseModel):
    user_text: str = Field(min_length=1)
    repo_root: str = Field(min_length=1)
    user_id: Optional[str] = None


def _build_orchestrator() -> RequestOrchestrator:
    endpoint = os.getenv("OLLAMA_ENDPOINT", "http://localhost:11434/api/generate")
    model = os.getenv("OLLAMA_MODEL", "gemma4:e4b")
    timeout_seconds = float(os.getenv("OLLAMA_TIMEOUT_SECONDS", "60"))
    retries = int(os.getenv("OLLAMA_RETRIES", "2"))

    settings = OllamaSettings(
        endpoint=endpoint,
        model=model,
        timeout_seconds=timeout_seconds,
        retries=retries,
    )
    client = OllamaClient(settings=settings)

    log_path = Path(__file__).resolve().parent / "logs" / "actions.log"
    return RequestOrchestrator(model_client=client, log_path=str(log_path))


app = FastAPI(title="Coding Assistant Orchestrator", version="0.1.0")
orchestrator = _build_orchestrator()


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/request")
def process_request(body: RequestBody) -> dict:
    req = UserRequest(user_text=body.user_text, repo_root=body.repo_root, user_id=body.user_id)
    return orchestrator.handle_request(req)


@app.get("/recovery/unfinished")
def recovery_unfinished() -> dict[str, list[str]]:
    unfinished = find_unfinished_requests(str(orchestrator.log_path))
    return {"unfinished_request_ids": unfinished}
