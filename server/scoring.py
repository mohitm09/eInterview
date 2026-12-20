import hashlib
import math
import re


EMBEDDING_DIMENSIONS = 384
SHORTLIST_SCORE_THRESHOLD = 60.0


def shortlist_status_for_score(score: float | None) -> str | None:
    if score is None:
        return None
    return "shortlisted" if score >= SHORTLIST_SCORE_THRESHOLD else "not_shortlisted"


def embed_text(text: str) -> list[float]:
    vector = [0.0] * EMBEDDING_DIMENSIONS
    tokens = re.findall(r"[a-z0-9]+", text.lower())
    for token in tokens:
        digest = hashlib.sha256(token.encode("utf-8")).digest()
        index = int.from_bytes(digest[:4], "big") % EMBEDDING_DIMENSIONS
        sign = 1.0 if digest[4] & 1 else -1.0
        vector[index] += sign

    norm = math.sqrt(sum(value * value for value in vector))
    if norm:
        vector = [value / norm for value in vector]
    return vector


def cosine_similarity(left: list[float], right: list[float]) -> float:
    if len(left) != len(right):
        raise ValueError("Embedding dimensions do not match")
    denominator = math.sqrt(sum(value * value for value in left)) * math.sqrt(
        sum(value * value for value in right)
    )
    if denominator == 0:
        return 0.0
    return sum(a * b for a, b in zip(left, right)) / denominator


def embedding_match_score(
    resume_embedding: list[float],
    job_description_embedding: list[float],
) -> float:
    if not any(resume_embedding) or not any(job_description_embedding):
        return 0.0
    similarity = cosine_similarity(resume_embedding, job_description_embedding)
    return round(max(0.0, min(1.0, (similarity + 1.0) / 2.0)) * 100.0, 2)


def resume_score(resume_text: str, job_description: str) -> float:
    if not resume_text.strip() or not job_description.strip():
        return 0.0
    return embedding_match_score(
        embed_text(resume_text),
        embed_text(job_description),
    )
