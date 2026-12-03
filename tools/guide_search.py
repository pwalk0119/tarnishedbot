"""Search the Limgrave walkthrough entries stored in ChromaDB.

The index is built by pipeline/load_guide.py. A search embeds the question with
the same model used for loading, adds a bonus for shared words and for entries named
in the question, and returns the best chunks (one section of one entry each) with
their title, section, status and source. The word bonus matters for item names, which
meaning alone often misses.

Index location: $TARNISHEDBOT_CHROMA_PATH, else data/chroma.
"""

from __future__ import annotations

import math
import os
import re
from collections import Counter
from collections.abc import Callable, Sequence
from functools import lru_cache
from pathlib import Path

import chromadb
from pydantic import BaseModel

COLLECTION = "guide"
EMBEDDING_MODEL = "sentence-transformers/all-MiniLM-L6-v2"
DEFAULT_CHROMA_PATH = Path("data/chroma")
MAX_RESULTS = 8
WORD_WEIGHT = 0.3
NAME_BONUS = 0.15
CHUNKS_PER_UNNAMED_ENTRY = 3
# Same types as the entry templates in guide/templates.
ENTRY_TYPES = ("region", "dungeon", "landmark", "npc", "field_boss", "boss", "enemy")

Embedder = Callable[[Sequence[str]], list[list[float]]]


class GuideHit(BaseModel):
    title: str
    section: str
    type: str
    region: str
    text: str
    # Meaning match plus word bonuses, capped at 1. About 0.3 or less = probably unrelated.
    score: float
    status: str
    source: str
    credit: str | None = None


class GuideSearchResult(BaseModel):
    query: str
    hits: list[GuideHit]
    note: str | None = None


# ------------------------------------------------------------------ setup


def chroma_path() -> Path:
    return Path(os.environ.get("TARNISHEDBOT_CHROMA_PATH", DEFAULT_CHROMA_PATH))


def open_client(path: str | Path) -> chromadb.ClientAPI:
    settings = chromadb.Settings(anonymized_telemetry=False)
    return chromadb.PersistentClient(path=str(path), settings=settings)


@lru_cache(maxsize=1)
def _model():
    # Imported here: loading torch is slow, and only real searches need it.
    from sentence_transformers import SentenceTransformer

    return SentenceTransformer(EMBEDDING_MODEL)


def _embed(texts: Sequence[str]) -> list[list[float]]:
    vectors = _model().encode(list(texts), normalize_embeddings=True)
    return [v.tolist() for v in vectors]


def get_embedder() -> Embedder:
    """The embedding function for loading and searching. Tests replace this."""
    return _embed


@lru_cache(maxsize=4)
def _collection(path: str):
    client = open_client(path)
    if COLLECTION not in [c.name for c in client.list_collections()]:
        raise ValueError(
            "The guide index hasn't been built. Run: uv run python -m pipeline.load_guide"
        )
    return client.get_collection(COLLECTION, embedding_function=None)


def clear_cache() -> None:
    _collection.cache_clear()


def credit_for(source: str) -> str | None:
    if source.startswith("fandom:"):
        url = source.removeprefix("fandom:")
        return f"Text from the Elden Ring Fandom wiki ({url}), licensed CC BY-SA."
    return None


# ------------------------------------------------------------------ search

WORD_RE = re.compile(r"[a-z0-9]+")
STOPWORDS = frozenset(
    "a an and are at be beat best can do does find for from get how i in is it me my of on or "
    "should tell the there to what when where which who why with you about".split()
)


def _words(text: str) -> list[str]:
    # Apostrophes are dropped so "Margit's" and "Margits" match.
    return WORD_RE.findall(text.lower().replace("'", "").replace("\u2019", ""))


def word_scores(query: str, texts: Sequence[str]) -> list[float]:
    """How much of the query's wording each text contains, 0 to 1. Rare words count more."""
    terms = {w for w in _words(query) if w not in STOPWORDS}
    if not terms or not texts:
        return [0.0] * len(texts)
    sets = [set(_words(t)) for t in texts]
    weight = {t: math.log(1 + len(sets) / (1 + sum(t in s for s in sets))) for t in terms}
    total = sum(weight.values())
    return [sum(weight[t] for t in terms & s) / total for s in sets]


def names_entry(query: str, names: Sequence[str]) -> bool:
    """True if the query contains one of the entry's names as whole words, in order."""
    padded = f" {' '.join(_words(query))} "
    return any(n and f" {' '.join(_words(n))} " in padded for n in names)


def search_guide(
    query: str,
    entry_type: str | None = None,
    limit: int = MAX_RESULTS,
    *,
    path: str | Path | None = None,
    embedder: Embedder | None = None,
) -> GuideSearchResult:
    """Return the guide chunks closest in meaning to query, best first."""
    query = query.strip()
    if not query:
        raise ValueError("query is empty")
    limit = max(1, min(limit, MAX_RESULTS))

    collection = _collection(str(path or chroma_path()))
    where = {"type": entry_type} if entry_type else None
    if collection.count() == 0:
        return GuideSearchResult(
            query=query,
            hits=[],
            note="The guide index is empty: no entries have been verified and loaded yet.",
        )

    embed = embedder or get_embedder()
    res = collection.query(
        query_embeddings=embed([query]),
        # Every chunk: word matches can lift one that meaning alone ranks low.
        n_results=collection.count(),
        where=where,
        include=["documents", "metadatas", "distances"],
    )
    texts = res["documents"][0]
    words = word_scores(query, texts)
    ranked = []
    for text, meta, distance, word in zip(
        texts, res["metadatas"][0], res["distances"][0], words, strict=True
    ):
        score = 1 - float(distance) + WORD_WEIGHT * word
        named = names_entry(query, [str(meta["title"]), *str(meta.get("aliases", "")).split("|")])
        if named:
            score += NAME_BONUS
        ranked.append((score, named, text, meta))
    ranked.sort(key=lambda r: -r[0])

    # An entry the question names may fill the results; any other gets a few chunks, so one
    # entry that merely matches well can't crowd out the rest.
    kept, per_entry = [], Counter()
    for item in ranked:
        title = str(item[3]["title"])
        if item[1] or per_entry[title] < CHUNKS_PER_UNNAMED_ENTRY:
            kept.append(item)
            per_entry[title] += 1
        if len(kept) == limit:
            break

    hits = []
    for score, _, text, meta in kept:
        source = str(meta.get("source", "original"))
        hits.append(
            GuideHit(
                title=str(meta["title"]),
                section=str(meta["section"]),
                type=str(meta["type"]),
                region=str(meta["region"]),
                text=text,
                score=round(min(score, 1.0), 3),
                status=str(meta["status"]),
                source=source,
                credit=credit_for(source),
            )
        )
    note = None if hits else f"No guide entries of type {entry_type!r} matched."
    return GuideSearchResult(query=query, hits=hits, note=note)
