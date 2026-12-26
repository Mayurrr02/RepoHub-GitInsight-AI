import asyncio
import hashlib
import json
import logging
import math
from typing import Sequence
from app.core.config import get_settings

logger = logging.getLogger("repohub.embeddings")
_EMBED_BATCH_SIZE = 50


def cosine_similarity(v1: list[float], v2: list[float]) -> float:
    """Compute cosine similarity between two float vectors."""
    if not v1 or not v2 or len(v1) != len(v2):
        return 0.0
    dot_product = sum(a * b for a, b in zip(v1, v2))
    magnitude1 = math.sqrt(sum(a * a for a in v1))
    magnitude2 = math.sqrt(sum(b * b for b in v2))
    if magnitude1 == 0.0 or magnitude2 == 0.0:
        return 0.0
    return dot_product / (magnitude1 * magnitude2)


def generate_deterministic_embedding(text: str, dim: int = 64) -> list[float]:
    """Fallback deterministic pseudovector for offline development and testing."""
    vector = []
    for i in range(dim):
        h = hashlib.sha256(f"{text}_{i}".encode("utf-8")).digest()
        val = int.from_bytes(h[:4], "big", signed=True) / (2**31 - 1)
        vector.append(round(val, 6))
    # Normalize
    norm = math.sqrt(sum(x * x for x in vector)) or 1.0
    return [round(x / norm, 6) for x in vector]


class EmbeddingService:
    async def get_embedding(self, text: str) -> list[float]:
        """Generate embedding vector for a single string."""
        results = await self.get_embeddings_batch([text])
        return results[0] if results else generate_deterministic_embedding(text)

    async def get_embeddings_batch(self, texts: Sequence[str]) -> list[list[float]]:
        """Generate embeddings in batch with provider fallback."""
        if not texts:
            return []

        settings = get_settings()
        # Try Google GenAI if key is configured
        if settings.gemini_api_key:
            try:
                from google import genai
                client = genai.Client(
                    api_key=settings.gemini_api_key,
                    http_options=genai.types.HttpOptions(
                        timeout=15000,
                        retry_options=genai.types.HttpRetryOptions(attempts=2),
                    ),
                )

                def _embed_chunked(model_name: str, all_texts: list[str]) -> list[list[float]] | None:
                    collected: list[list[float]] = []
                    for start in range(0, len(all_texts), _EMBED_BATCH_SIZE):
                        batch = all_texts[start:start + _EMBED_BATCH_SIZE]
                        response = client.models.embed_content(
                            model=model_name,
                            contents=batch,
                        )
                        if not response or not getattr(response, "embeddings", None):
                            return None
                        batch_vecs = [
                            [float(x) for x in emb.values]
                            for emb in response.embeddings
                            if hasattr(emb, "values")
                        ]
                        if len(batch_vecs) != len(batch):
                            return None
                        collected.extend(batch_vecs)
                    return collected if len(collected) == len(all_texts) else None

                text_list = list(texts)
                for model_name in ("gemini-embedding-001", "gemini-embedding-2"):
                    try:
                        embeddings = await asyncio.to_thread(_embed_chunked, model_name, text_list)
                        if embeddings is not None:
                            return embeddings
                    except Exception:
                        continue
            except Exception as exc:
                logger.warning(f"Google GenAI embedding call failed ({exc}). Using deterministic fallback.")

        # Fallback to deterministic pseudo-embeddings
        return [generate_deterministic_embedding(t) for t in texts]


embedding_service = EmbeddingService()
