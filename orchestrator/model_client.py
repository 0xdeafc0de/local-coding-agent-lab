"""HTTP client wrapper for Ollama text generation."""

from __future__ import annotations

from dataclasses import dataclass

import httpx


@dataclass(frozen=True)
class OllamaSettings:
    endpoint: str = "http://localhost:11434/api/generate"
    model: str = "gemma4:e4b"
    timeout_seconds: float = 60.0
    max_tokens: int = 1024
    temperature: float = 0.0
    retries: int = 2


class OllamaClient:
    """Minimal synchronous Ollama client with one-shot generation."""

    def __init__(self, settings: OllamaSettings | None = None) -> None:
        self.settings = settings or OllamaSettings()

    def generate(self, prompt: str) -> str:
        payload = {
            "model": self.settings.model,
            "prompt": prompt,
            "stream": False,
            "options": {
                "temperature": self.settings.temperature,
                "num_predict": self.settings.max_tokens,
            },
        }

        last_error: Exception | None = None
        attempts = max(0, self.settings.retries) + 1

        for _ in range(attempts):
            try:
                with httpx.Client(timeout=self.settings.timeout_seconds) as client:
                    response = client.post(self.settings.endpoint, json=payload)
                    response.raise_for_status()
                    body = response.json()
                return str(body.get("response", "")).strip()
            except (httpx.TimeoutException, httpx.TransportError, httpx.HTTPStatusError) as exc:
                last_error = exc

        raise RuntimeError(f"Ollama call failed after retries: {last_error}")
