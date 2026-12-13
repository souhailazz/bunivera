from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from typing import Any


class OllamaError(RuntimeError):
    pass


class OllamaService:
    def __init__(
        self,
        *,
        base_url: str = "http://127.0.0.1:11434",
        model: str = "gemma3:12b",
        embedding_model: str = "bge-m3",
        timeout: int = 300,
        retries: int = 2,
        context_size: int = 8192,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.embedding_model = embedding_model
        self.timeout = timeout
        self.retries = retries
        self.context_size = context_size
        self.api_key = "local-ollama"

    def generate(
        self,
        prompt: str,
        *,
        temperature: float = 0.1,
        max_tokens: int = 8192,
        json_mode: bool = False,
        model: str | None = None,
    ) -> str:
        effective_prompt = prompt
        if json_mode:
            effective_prompt = (
                "Return valid JSON only. Do not include markdown fences or explanatory text.\n\n"
                + prompt
            )
        payload: dict[str, Any] = {
            "model": model or self.model,
            "prompt": effective_prompt,
            "stream": False,
            "options": {
                "temperature": temperature,
                "num_predict": max_tokens,
                "num_ctx": self.context_size,
            },
        }
        if json_mode:
            payload["format"] = "json"
        data = self._post_json("/api/generate", payload)
        return str(data.get("response") or "").strip()

    def embed(self, text: str, *, model: str | None = None) -> list[float]:
        payload = {"model": model or self.embedding_model, "input": text}
        data = self._post_json("/api/embed", payload)
        embeddings = data.get("embeddings")
        if isinstance(embeddings, list) and embeddings and isinstance(embeddings[0], list):
            return [float(value) for value in embeddings[0]]

        payload = {"model": model or self.embedding_model, "prompt": text}
        data = self._post_json("/api/embeddings", payload)
        embedding = data.get("embedding")
        if isinstance(embedding, list):
            return [float(value) for value in embedding]
        raise OllamaError("Ollama did not return an embedding vector.")

    def embed_many(self, texts: list[str], *, model: str | None = None) -> list[list[float]]:
        """Embed a bounded batch with Ollama's local embedding endpoint."""
        if not texts:
            return []
        data = self._post_json("/api/embed", {"model": model or self.embedding_model, "input": texts})
        embeddings = data.get("embeddings")
        if not isinstance(embeddings, list) or len(embeddings) != len(texts):
            raise OllamaError("Ollama returned an incomplete embedding batch.")
        vectors: list[list[float]] = []
        for vector in embeddings:
            if not isinstance(vector, list) or not vector:
                raise OllamaError("Ollama returned an invalid embedding vector.")
            vectors.append([float(value) for value in vector])
        return vectors

    def _post_json(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        body = json.dumps(payload).encode("utf-8")
        last_error: Exception | None = None
        for attempt in range(self.retries + 1):
            req = urllib.request.Request(
                self.base_url + path,
                data=body,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    return json.loads(resp.read().decode("utf-8"))
            except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
                last_error = exc
                if attempt < self.retries:
                    time.sleep(0.5 * (attempt + 1))
                    continue
        raise OllamaError(
            f"Ollama request failed at {self.base_url}{path}. "
            f"Is Ollama running and is the model pulled? Last error: {last_error}"
        )
