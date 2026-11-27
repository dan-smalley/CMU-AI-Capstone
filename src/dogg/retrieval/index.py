"""The retrieval index: BM25 beside Chroma, merged with equal weights (spec §12, S11, S20, S28).

Chunks live in `<state>/chroma/<project>.json` with the commit each branch was indexed at, so a
refresh only re-reads a branch that moved, and replacing a branch's chunks drops superseded
text (S20). BM25 is built from those chunks. Vectors go to a Chroma collection beside them, only
when an embedder is given: by default that is Chroma's own model when it is already cached, and
nothing ever downloads it (S28). Without one, search ranks by BM25 alone and says so once per
process in a guardrail span.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import tempfile
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Literal

from dogg import tracing
from dogg.models import DocAnchor, IssueSummary, RetrievedPassage
from dogg.retrieval.chunk import chunk

Embedder = Callable[[list[str]], Sequence[Sequence[float]]]
Kind = Literal["doc", "issue"]
ISSUES = "issues"  # the branch label issue chunks carry; their revision is kept apart
_TOKEN = re.compile(r"\w+")
_reported_bm25_only = False


@dataclass(frozen=True)
class DocText:
    branch: str
    path: str
    text: str
    commit: str


def _model_class() -> Any:
    from chromadb.utils.embedding_functions.onnx_mini_lm_l6_v2 import ONNXMiniLM_L6_V2

    return ONNXMiniLM_L6_V2


# Every file Chroma checks before it decides to download (chromadb 1.5); a partial cache counts
# as missing, so an embedding call can never fall into the download path.
MODEL_FILES = (
    "config.json",
    "model.onnx",
    "special_tokens_map.json",
    "tokenizer_config.json",
    "tokenizer.json",
    "vocab.txt",
)


def embedder_available() -> bool:
    """Whether Chroma's default model is already in its cache. Never downloads it."""
    model = _model_class()
    folder = Path(model.DOWNLOAD_PATH) / model.EXTRACTED_FOLDER_NAME
    return all((folder / name).is_file() for name in MODEL_FILES)


def default_embedder() -> Embedder | None:
    """Chroma's default model when it is cached, else None (BM25 alone)."""
    if not embedder_available():
        return None
    model = _model_class()()

    def embed(texts: list[str]) -> list[list[float]]:
        return [list(map(float, v)) for v in model(texts)]

    return embed


def _digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode("utf-8")).hexdigest()


def _chunk_id(branch: str, path: str, line: int, n: int, text: str) -> str:
    """A chunk's ID carries a hash of its text, so edited text gets a new ID and a new vector
    rather than keeping the old text's embedding."""
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]
    return f"{branch}:{path}:{line}:{n}:{digest}"


def _tokens(text: str) -> list[str]:
    return _TOKEN.findall(text.lower())


def _bm25(
    corpus: list[list[str]], query: list[str], k1: float = 1.5, b: float = 0.75
) -> list[float]:
    """Okapi BM25 with Lucene's IDF, log(1 + (N - n + 0.5) / (n + 0.5)), which stays positive
    for every word, so a word in most chunks still counts for a little and a chunk that repeats
    a query word never ranks below one that has it once. (rank-bm25's BM25Okapi can give such
    a word a negative IDF and invert the order.)"""
    n_docs = len(corpus)
    if not n_docs:
        return []
    lengths = [len(doc) for doc in corpus]
    average = sum(lengths) / n_docs or 1.0
    counts = [Counter(doc) for doc in corpus]
    frequency = Counter(word for doc in counts for word in doc)
    idf = {
        word: math.log(1 + (n_docs - frequency[word] + 0.5) / (frequency[word] + 0.5))
        for word in set(query)
    }
    scores = []
    for doc, length in zip(counts, lengths, strict=True):
        score = 0.0
        for word in query:
            tf = doc.get(word, 0)
            if tf:
                score += idf[word] * tf * (k1 + 1) / (tf + k1 * (1 - b + b * length / average))
        scores.append(score)
    return scores


def _normalise(scores: dict[str, float]) -> dict[str, float]:
    if not scores:
        return {}
    low, high = min(scores.values()), max(scores.values())
    if high == low:
        return {k: 1.0 for k in scores}
    return {k: (v - low) / (high - low) for k, v in scores.items()}


def _write_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(text)
    os.replace(tmp, path)


def _report_bm25_only() -> None:
    global _reported_bm25_only
    if _reported_bm25_only:
        return
    _reported_bm25_only = True
    with tracing.span("guardrail", "retrieval-bm25-only") as s:
        s.output = {"reason": "embedding model not cached; ranking by BM25 alone (S28)"}


class Index:
    def __init__(self, state: Path, embedder: Embedder | None) -> None:
        self.dir = state / "chroma"
        self.embedder = embedder
        self._client: Any = None

    # --- Storage ---

    def _path(self, project: str) -> Path:
        return self.dir / f"{project}.json"

    def _load(self, project: str) -> dict[str, Any]:
        path = self._path(project)
        if not path.is_file():
            return {"revisions": {}, "chunks": []}
        data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
        return data

    def _collection(self, project: str) -> Any:
        import chromadb
        from chromadb.config import Settings

        if self._client is None:
            self._client = chromadb.PersistentClient(
                path=str(self.dir), settings=Settings(anonymized_telemetry=False)
            )
        return self._client.get_or_create_collection(
            name=f"dogg-{project}", embedding_function=None, metadata={"hnsw:space": "cosine"}
        )

    # --- Refresh ---

    def refresh(
        self,
        project: str,
        branches: dict[str, str],
        docs: Sequence[DocText],
        issues: Sequence[IssueSummary],
    ) -> None:
        """Replace the chunks of each branch whose commit moved, and of the issues when they
        changed. A branch no longer listed is dropped."""
        data = self._load(project)
        # Revisions live apart from branch names, so a branch called "issues" can't collide.
        # A branch's revision is its commit plus the doc paths read from it, so adding or
        # dropping a doc rebuilds it even when the commit has not moved.
        known_branches: dict[str, str] = data.get("revisions", {}).get("branches", {})
        known_issues: str | None = data.get("revisions", {}).get("issues")
        paths: dict[str, set[str]] = {}
        for doc in docs:
            paths.setdefault(doc.branch, set()).add(doc.path)
        wanted = {
            name: f"{sha}:{_digest(sorted(paths.get(name, set())))}"
            for name, sha in branches.items()
        }
        issues_key = _digest([i.model_dump(mode="json") for i in issues])
        stale = {
            b for b in set(known_branches) | set(wanted) if known_branches.get(b) != wanted.get(b)
        }
        issues_stale = known_issues != issues_key
        if not stale and not issues_stale:
            self._sync_vectors(project, data["chunks"])
            return
        chunks = [
            c
            for c in data["chunks"]
            if not (c["kind"] == "doc" and c["branch"] in stale)
            and not (c["kind"] == "issue" and issues_stale)
        ]
        for doc in docs:
            if doc.branch in stale and doc.branch in branches:
                for c in chunk(doc.text, doc.path):
                    chunks.append(
                        {
                            "id": _chunk_id(doc.branch, doc.path, c.line, len(chunks), c.text),
                            "kind": "doc",
                            "doc": doc.path,
                            "branch": doc.branch,
                            "commit": doc.commit,
                            **{k: v for k, v in asdict(c).items() if k != "path"},
                        }
                    )
        if issues_stale:
            for issue in issues:
                heading = f"#{issue.number} {issue.title}"
                for n, c in enumerate(
                    chunk(f"{issue.title}\n\n{issue.body}", f"issues/{issue.number}")
                ):
                    chunks.append(
                        {
                            "id": _chunk_id(ISSUES, str(issue.number), 0, n, c.text),
                            "kind": "issue",
                            "doc": f"issues/{issue.number}",
                            "branch": ISSUES,
                            "commit": None,
                            "heading": heading,
                            "line": c.line,
                            "text": c.text,
                        }
                    )
        data = {"revisions": {"branches": wanted, "issues": issues_key}, "chunks": chunks}
        _write_atomic(self._path(project), json.dumps(data))
        self._sync_vectors(project, chunks)

    def _sync_vectors(self, project: str, chunks: list[dict[str, Any]]) -> None:
        if self.embedder is None:
            return
        collection = self._collection(project)
        have = set(collection.get(include=[])["ids"])
        want = {c["id"]: c for c in chunks}
        gone = sorted(have - set(want))
        if gone:
            collection.delete(ids=gone)
        new = [want[i] for i in sorted(set(want) - have)]
        if new:
            vectors = self.embedder([c["text"] for c in new])
            collection.add(
                ids=[c["id"] for c in new],
                embeddings=[list(v) for v in vectors],
                metadatas=[{"kind": c["kind"], "branch": c["branch"]} for c in new],
            )

    # --- Search ---

    def search(
        self,
        project: str,
        query: str,
        k: int = 8,
        branch: str | None = None,
        kind: Kind | None = None,
    ) -> list[RetrievedPassage]:

        corpus = self._load(project)["chunks"]
        if not corpus:
            return []
        # Scored over the whole project, so word weights do not depend on the filters.
        scores_all = _bm25([_tokens(c["text"]) for c in corpus], _tokens(query))
        raw = dict(zip((c["id"] for c in corpus), scores_all, strict=True))
        chunks = [
            c
            for c in corpus
            if (branch is None or c["branch"] == branch) and (kind is None or c["kind"] == kind)
        ]
        # A chunk is a keyword match when it shares a word with the query. BM25's own scores can
        # be zero or negative in a small corpus, so they rank matches but do not decide them.
        words = set(_tokens(query))
        lexical = {c["id"]: float(raw[c["id"]]) for c in chunks if words & set(_tokens(c["text"]))}
        scores = {key: 0.5 * value for key, value in _normalise(lexical).items()}
        if self.embedder is None:
            _report_bm25_only()
            scores = _normalise(lexical)
        else:
            # Another process may refresh between the snapshot and the query; a hit the
            # snapshot doesn't hold is dropped rather than failing the search.
            by_id_now = {c["id"] for c in chunks}
            vector = {
                key: value
                for key, value in self._vector_scores(project, query, branch, kind, k).items()
                if key in by_id_now
            }
            for key, value in _normalise(vector).items():
                scores[key] = scores.get(key, 0.0) + 0.5 * value
        by_id = {c["id"]: c for c in chunks}
        ranked = sorted(scores.items(), key=lambda pair: (-pair[1], pair[0]))[:k]
        return [self._passage(by_id[key], score) for key, score in ranked]

    def _vector_scores(
        self, project: str, query: str, branch: str | None, kind: Kind | None, k: int
    ) -> dict[str, float]:
        """Cosine similarity for the nearest chunks, with the filters applied inside the query,
        so chunks from other branches or kinds cannot crowd out the eligible ones."""
        assert self.embedder is not None
        collection = self._collection(project)
        conditions: list[dict[str, Any]] = []
        if branch is not None:
            conditions.append({"branch": branch})
        if kind is not None:
            conditions.append({"kind": kind})
        where: dict[str, Any] | None = (
            None
            if not conditions
            else conditions[0]
            if len(conditions) == 1
            else {"$and": conditions}
        )
        eligible = (
            len(collection.get(where=where, include=[])["ids"]) if where else collection.count()
        )
        if not eligible:
            return {}
        (vector,) = self.embedder([query])
        result = collection.query(
            query_embeddings=[list(vector)],
            n_results=min(eligible, max(k * 4, 20)),
            where=where,
            include=["distances"],
        )
        ids, distances = result["ids"][0], result["distances"][0]
        return {i: 1.0 - float(d) for i, d in zip(ids, distances, strict=True)}

    @staticmethod
    def _passage(c: dict[str, Any], score: float) -> RetrievedPassage:
        return RetrievedPassage(
            doc=c["doc"],
            anchor=DocAnchor(
                path=c["doc"],
                branch=c["branch"],
                commit=c["commit"],
                heading=c["heading"],
                line=c["line"],
            ),
            text=c["text"],
            score=round(score, 6),
        )
