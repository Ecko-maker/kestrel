"""Embeddings on this computer's Ollama only (design 2.2). There is never a cloud embedder.

`nomic-embed-text` v1.5 (768 dimensions) with the model card's prefixes. If Ollama isn't running, or OLLAMA_BASE_URL
points anywhere but this computer, `get_embedder()` returns None and search is keyword-only (design 2.1, fallback).
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import urllib.request
from typing import Protocol
from urllib.parse import urlsplit

DEFAULT_MODEL = "nomic-embed-text"
DIMENSION = 768
PREFIX = {"document": "search_document: ", "query": "search_query: "}
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}
BATCH = 32


class EmbedError(Exception):
    """The embedder can't be used (said why)."""


class Embedder(Protocol):
    name: str
    digest: str
    dimension: int

    def embed(self, texts: list[str], kind: str) -> list[list[float]]: ...


def describe(e: Embedder | None) -> dict[str, object] | None:
    return None if e is None else {"name": e.name, "digest": e.digest, "dimension": e.dimension}


def _root(env: dict[str, str] | os._Environ[str]) -> str:
    base = (env.get("OLLAMA_BASE_URL") or "http://localhost:11434/v1").strip()
    host = urlsplit(base).hostname or ""
    if host not in LOCAL_HOSTS:
        raise EmbedError(f"embeddings run only on this computer, and OLLAMA_BASE_URL points at {host or 'nothing'}")
    return base.rstrip("/").removesuffix("/v1")


class OllamaEmbedder:
    def __init__(self, model: str = DEFAULT_MODEL, env: dict[str, str] | None = None, timeout: float = 60.0):
        self.root = _root(os.environ if env is None else env)
        self.timeout = timeout
        self.name = model
        self.digest = self._digest(model)
        self.dimension = len(self._post([PREFIX["query"] + "dimension check"])[0])

    def _get(self, path: str) -> dict:
        with urllib.request.urlopen(f"{self.root}{path}", timeout=5) as r:
            return json.loads(r.read().decode("utf-8"))

    def _digest(self, model: str) -> str:
        try:
            tags = self._get("/api/tags")
        except OSError as e:
            raise EmbedError(f"Ollama isn't reachable on this computer ({e.__class__.__name__})") from None
        want = model if ":" in model else f"{model}:latest"
        for m in tags.get("models") or []:
            if m.get("name") in (model, want):
                return str(m.get("digest") or "")[:12]
        raise EmbedError(f"{model} isn't pulled in Ollama (ollama pull {model}, about 274 MB)")

    def _post(self, texts: list[str]) -> list[list[float]]:
        body = json.dumps({"model": self.name, "input": texts}).encode("utf-8")
        req = urllib.request.Request(f"{self.root}/api/embed", body, {"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                data = json.loads(r.read().decode("utf-8"))
        except OSError as e:
            raise EmbedError(f"Ollama's embed call failed ({e.__class__.__name__})") from None
        vecs = data.get("embeddings")
        if not isinstance(vecs, list) or len(vecs) != len(texts):
            raise EmbedError("Ollama returned no embeddings")
        return [[float(x) for x in v] for v in vecs]

    def embed(self, texts: list[str], kind: str) -> list[list[float]]:
        out: list[list[float]] = []
        for i in range(0, len(texts), BATCH):
            out += self._post([PREFIX[kind] + t for t in texts[i : i + BATCH]])
        return out


def get_embedder(model: str = DEFAULT_MODEL) -> tuple[Embedder | None, str | None]:
    """(the embedder, None) or (None, why keyword-only)."""
    try:
        return OllamaEmbedder(model), None
    except EmbedError as e:
        return None, str(e)


class HashEmbedder:
    """A deterministic stand-in for tests and offline checks (hashed word and character-trigram counts): not a
    language model, so it's never the measured embedder."""

    name = "hash-test"
    digest = "none"

    def __init__(self, dimension: int = 64):
        self.dimension = dimension

    def embed(self, texts: list[str], kind: str) -> list[list[float]]:
        out = []
        for t in texts:
            v = [0.0] * self.dimension
            words = re.findall(r"[a-z0-9]+", t.lower())
            feats = words + [w[i : i + 3] for w in words for i in range(max(1, len(w) - 2))]
            for f in feats:
                h = int.from_bytes(hashlib.sha256(f.encode()).digest()[:4], "little")
                v[h % self.dimension] += 1.0
            norm = math.sqrt(sum(x * x for x in v)) or 1.0
            out.append([x / norm for x in v])
        return out
