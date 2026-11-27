"""Task 2.5: retrieval over docs and issues, and `search_docs` (spec §12, S11, S20, S28)."""

from __future__ import annotations

import asyncio
import itertools
import json
import sys
from pathlib import Path
from typing import Any

import pytest
from langchain_mcp_adapters.client import MultiServerMCPClient
from typer.testing import CliRunner

from dogg import tracing
from dogg.cli import app
from dogg.gitops import git, read_file_at
from dogg.models import IssueSummary, Project, ProjectSources, RepoRef
from dogg.retrieval import index as index_module
from dogg.retrieval.chunk import MAX_CHARS, OVERLAP, chunk
from dogg.retrieval.index import DocText, Index, embedder_available
from dogg.store import ProjectRecord, Store
from tests.support import PLANNING, clone_sample

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
REPO = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def _fresh_process(monkeypatch: pytest.MonkeyPatch) -> None:
    """The BM25-only notice is once per process; each test starts as a new process would."""
    monkeypatch.setattr(index_module, "_reported_bm25_only", False)


# --- Chunking ---


def test_a_long_section_is_split_with_overlap() -> None:
    body = " ".join(f"word{i}" for i in range(900))  # about 6,000 characters
    chunks = chunk(f"# Title\n\nIntro.\n\n## Long\n\n{body}\n\n## Short\n\nEnd.\n", "doc.md")
    long = [c for c in chunks if c.heading == "Long"]
    assert len(long) > 4
    assert all(len(c.text) <= MAX_CHARS for c in chunks)
    for first, second in itertools.pairwise(long):
        assert second.text[:OVERLAP] == first.text[-OVERLAP:]
    assert [c.heading for c in chunks if c.heading != "Long"] == ["Title", "Short"]
    assert chunks[-1].text == "## Short\n\nEnd."


def test_text_before_any_heading_is_kept() -> None:
    (only,) = chunk("Just a note.\n", "notes.md")
    assert only.heading is None
    assert only.text == "Just a note."


SAMPLE_DOCS = [
    "trailpost-design-reference.md",
    "trailpost-implementation-plan.md",
    "spec/README.md",
    "docs/naming.md",
    "README.md",
]


@pytest.fixture(scope="module")
def sample(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return clone_sample(tmp_path_factory.mktemp("retrieval") / "sample")


def test_decision_tables_are_never_chunked(sample: Path) -> None:
    for path in SAMPLE_DOCS:
        text = read_file_at(sample, f"origin/{PLANNING}", path) or ""
        for c in chunk(text, path):
            assert "Ramifications" not in c.text, path
            assert "| S1 |" not in c.text, path
            assert "(a) One small VM" not in c.text, path
    # Other tables, such as the roadmap, stay.
    readme = read_file_at(sample, f"origin/{PLANNING}", "README.md") or ""
    assert any("| 1 Notices |" in c.text for c in chunk(readme, "README.md"))


# --- The index ---


class ReverseEmbedder:
    """Ranks the reverse of BM25 for the test corpus: 'beta' texts sit next to the query."""

    def __call__(self, texts: list[str]) -> list[list[float]]:
        return [[1.0, 0.0] if ("beta" in t or t == "alpha") else [0.0, 1.0] for t in texts]


DOCS = [
    DocText("main", "a.md", "# A\n\nalpha alpha alpha\n", "c1"),
    DocText("main", "b.md", "# B\n\nbeta notes\n", "c1"),
    DocText("main", "c.md", "# C\n\ngamma notes\n", "c1"),
]


def test_the_two_rankings_merge(tmp_path: Path) -> None:
    index = Index(tmp_path, embedder=ReverseEmbedder())
    index.refresh("p", {"main": "c1"}, DOCS, [])
    hits = index.search("p", "alpha", k=2)
    assert {h.anchor.path for h in hits} == {"a.md", "b.md"}
    assert BM25_ONLY_SPANS(tmp_path) == 0


def test_bm25_alone_ranks_by_words(tmp_path: Path) -> None:
    index = Index(tmp_path, embedder=None)
    index.refresh("p", {"main": "c1"}, DOCS, [])
    assert [h.anchor.path for h in index.search("p", "alpha", k=1)] == ["a.md"]


def test_refreshing_after_a_doc_changes_drops_the_old_text(tmp_path: Path) -> None:
    index = Index(tmp_path, embedder=ReverseEmbedder())
    index.refresh("p", {"main": "c1"}, DOCS, [])
    changed = [DocText("main", "a.md", "# A\n\ndelta only\n", "c2"), *DOCS[1:]]
    index.refresh("p", {"main": "c2"}, changed, [])
    texts = [h.text for h in index.search("p", "alpha delta", k=10)]
    assert not any("alpha" in t for t in texts)
    assert any("delta" in t for t in texts)
    # A new Index over the same state reads the refreshed chunks.
    again = Index(tmp_path, embedder=None)
    assert not any("alpha" in h.text for h in again.search("p", "alpha", k=10))


def test_an_unchanged_branch_is_not_reindexed(tmp_path: Path) -> None:
    calls: list[int] = []

    class Counting(ReverseEmbedder):
        def __call__(self, texts: list[str]) -> list[list[float]]:
            calls.append(len(texts))
            return super().__call__(texts)

    index = Index(tmp_path, embedder=Counting())
    index.refresh("p", {"main": "c1"}, DOCS, [])
    embedded = sum(calls)
    index.refresh("p", {"main": "c1"}, DOCS, [])
    assert sum(calls) == embedded


def test_an_edited_chunk_gets_a_new_vector(tmp_path: Path) -> None:
    embedded: list[str] = []

    class Recording(ReverseEmbedder):
        def __call__(self, texts: list[str]) -> list[list[float]]:
            embedded.extend(texts)
            return super().__call__(texts)

    index = Index(tmp_path, embedder=Recording())
    index.refresh("p", {"main": "c1"}, DOCS, [])
    issue = IssueSummary(number=3, title="Notes", body="old words", url="file:///3")
    index.refresh("p", {"main": "c1"}, DOCS, [issue])
    embedded.clear()
    # Same branch commit for the doc, but its text changed; same issue number, new body.
    edited = [DocText("main", "a.md", "# A\n\nalpha rewritten\n", "c2"), *DOCS[1:]]
    index.refresh("p", {"main": "c2"}, edited, [issue.model_copy(update={"body": "new words"})])
    assert any("alpha rewritten" in t for t in embedded)
    assert any("new words" in t for t in embedded)
    collection = index._collection("p")
    stored = set(collection.get(include=[])["ids"])
    assert stored == {c["id"] for c in index._load("p")["chunks"]}


def test_a_keyword_match_counts_even_when_bm25_scores_it_zero(tmp_path: Path) -> None:
    # In a two-chunk corpus a word in exactly one chunk has an IDF of zero.
    index = Index(tmp_path, embedder=None)
    docs = [
        DocText("main", "a.md", "# A\n\nrare word\n", "c1"),
        DocText("main", "b.md", "# B\n\nother\n", "c1"),
    ]
    index.refresh("p", {"main": "c1"}, docs, [])
    assert [h.anchor.path for h in index.search("p", "rare")] == ["a.md"]
    single = Index(tmp_path / "one", embedder=None)
    single.refresh("p", {"main": "c1"}, docs[:1], [])
    assert [h.anchor.path for h in single.search("p", "rare")] == ["a.md"]


def test_more_occurrences_rank_higher_even_when_the_word_is_common(tmp_path: Path) -> None:
    # rank-bm25's BM25Okapi gives "alpha" a negative IDF here and ranks b.md first.
    index = Index(tmp_path, embedder=None)
    docs = [
        DocText("main", "a.md", "# A\n\nalpha alpha alpha\n", "c1"),
        DocText("main", "b.md", "# B\n\nalpha\n", "c1"),
    ]
    index.refresh("p", {"main": "c1"}, docs, [])
    assert [h.anchor.path for h in index.search("p", "alpha", k=1)] == ["a.md"]


def test_vector_filters_apply_before_the_nearest_are_cut(tmp_path: Path) -> None:
    class Near(ReverseEmbedder):  # every chunk on "other" is closer to the query
        def __call__(self, texts: list[str]) -> list[list[float]]:
            return [[1.0, 0.0] if ("other" in t or t == "q") else [0.6, 0.8] for t in texts]

    index = Index(tmp_path, embedder=Near())
    crowd = [DocText("other", f"o{i}.md", f"# O\n\nother {i}\n", "o1") for i in range(30)]
    target = DocText("main", "t.md", "# T\n\nsemantic target\n", "m1")
    index.refresh("p", {"main": "m1", "other": "o1"}, [*crowd, target], [])
    hits = index.search("p", "q", k=1, branch="main")
    assert [h.anchor.path for h in hits] == ["t.md"]


def test_a_branch_named_issues_is_not_mixed_up_with_the_issues(tmp_path: Path) -> None:
    index = Index(tmp_path, embedder=None)
    issue = IssueSummary(number=3, title="Notes", body="unchanged", url="file:///3")
    first = DocText("issues", "a.md", "# A\n\nold text\n", "i1")
    index.refresh("p", {"issues": "i1"}, [first], [issue])
    moved = DocText("issues", "a.md", "# A\n\nnew text\n", "i2")
    index.refresh("p", {"issues": "i2"}, [moved], [issue])
    texts = [h.text for h in index.search("p", "text", kind="doc")]
    assert texts == ["# A\n\nnew text"]
    assert index.search("p", "unchanged", kind="issue")  # the issue is still indexed


def test_a_doc_added_without_a_new_commit_is_indexed(tmp_path: Path) -> None:
    index = Index(tmp_path, embedder=None)
    index.refresh("p", {"main": "c1"}, DOCS[:1], [])
    index.refresh("p", {"main": "c1"}, DOCS, [])  # same commit, one more doc selected
    assert [h.anchor.path for h in index.search("p", "gamma")] == ["c.md"]
    index.refresh("p", {"main": "c1"}, DOCS[:1], [])  # and dropped again
    assert index.search("p", "gamma") == []


def test_a_partial_model_cache_is_not_available(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from chromadb.utils.embedding_functions.onnx_mini_lm_l6_v2 import ONNXMiniLM_L6_V2

    folder = tmp_path / "cache" / "onnx"
    folder.mkdir(parents=True)
    for name in ("config.json", "model.onnx", "tokenizer.json", "vocab.txt"):
        (folder / name).write_text("x")
    monkeypatch.setattr(ONNXMiniLM_L6_V2, "DOWNLOAD_PATH", str(tmp_path / "cache"))
    assert embedder_available() is False
    for name in ("special_tokens_map.json", "tokenizer_config.json"):
        (folder / name).write_text("x")
    assert embedder_available() is True


def test_a_vector_hit_missing_from_the_snapshot_is_dropped(tmp_path: Path) -> None:
    index = Index(tmp_path, embedder=ReverseEmbedder())
    index.refresh("p", {"main": "c1"}, DOCS, [])
    # Another process refreshes after this search took its snapshot: a vector exists for a
    # chunk the snapshot does not have.
    index._collection("p").add(
        ids=["ghost"], embeddings=[[1.0, 0.0]], metadatas=[{"kind": "doc", "branch": "main"}]
    )
    hits = index.search("p", "alpha", k=5)
    assert "ghost" not in {h.doc for h in hits}
    assert hits


def test_search_filters_by_branch_and_kind(tmp_path: Path) -> None:
    index = Index(tmp_path, embedder=None)
    issue = IssueSummary(number=3, title="Notes on alpha", body="alpha", url="file:///3")
    other = DocText("dev", "a.md", "# A\n\nalpha on dev\n", "d1")
    index.refresh("p", {"main": "c1", "dev": "d1"}, [*DOCS, other], [issue])
    assert {h.anchor.branch for h in index.search("p", "alpha", branch="dev")} == {"dev"}
    (hit,) = index.search("p", "alpha", kind="issue")
    assert hit.doc == "issues/3"
    assert hit.anchor.heading == "#3 Notes on alpha"


def _records(traces: Path) -> list[dict[str, Any]]:
    return [
        json.loads(line)
        for path in sorted(traces.glob("*.jsonl"))
        for line in path.read_text().splitlines()
    ]


def BM25_ONLY_SPANS(state: Path) -> int:
    return sum(1 for r in _records(state / "traces") if r["name"] == "retrieval-bm25-only")


def test_bm25_only_is_recorded_once_per_process(tmp_path: Path) -> None:
    tracing.configure(tracing.JsonlWriter(tmp_path / "traces"))
    index = Index(tmp_path, embedder=None)
    index.refresh("p", {"main": "c1"}, DOCS, [])
    index.search("p", "alpha")
    index.search("p", "beta")
    Index(tmp_path, embedder=None).search("p", "gamma")
    (record,) = [r for r in _records(tmp_path / "traces") if r["name"] == "retrieval-bm25-only"]
    assert record["kind"] == "guardrail"
    assert "not cached" in record["output"]["reason"]


def test_embedder_available_never_downloads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from chromadb.utils.embedding_functions.onnx_mini_lm_l6_v2 import ONNXMiniLM_L6_V2

    monkeypatch.setattr(ONNXMiniLM_L6_V2, "DOWNLOAD_PATH", str(tmp_path / "cache"))
    assert embedder_available() is False
    assert not (tmp_path / "cache").exists()


def test_config_check_names_the_retrieval_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from chromadb.utils.embedding_functions.onnx_mini_lm_l6_v2 import ONNXMiniLM_L6_V2

    monkeypatch.setattr(ONNXMiniLM_L6_V2, "DOWNLOAD_PATH", str(tmp_path / "cache"))
    monkeypatch.setenv("DOGG_HOME", str(tmp_path / "state"))
    result = CliRunner().invoke(app, ["config", "check", "--path", str(REPO / "dogg.example.toml")])
    assert "retrieval: BM25 only (embedding model not cached)" in result.output


# --- search_docs on the ledger ---


def _register(state: Path, repo: Path, extra_branches: list[str] | None = None) -> None:
    store = Store(state / "ledger.sqlite")
    store.save_project(
        ProjectRecord(
            project=Project(
                id="sample",
                repo=RepoRef(path=repo, default_branch="main"),
                step=11,
                docs=[],
                sources=ProjectSources(threads="recorded"),
            ),
            extra_branches=extra_branches or [],
        )
    )
    store.close()


def test_ledger_search_docs_finds_docs_and_issues(tmp_path: Path) -> None:
    from dogg.ledger import Ledger

    repo = clone_sample(tmp_path / "sample")
    _register(tmp_path / "state", repo)
    ledger = Ledger(tmp_path / "state", Store.in_state_dir(tmp_path / "state"))
    hits = ledger.search_docs("sample", "only officers may post closure notices", k=3)
    assert hits[0].doc == "issues/3"
    feasibility = ledger.search_docs("sample", "notices expire officer removes", kind="doc")
    assert feasibility[0].anchor.path == "architecture/feasibility.md"
    assert all(h.anchor.commit for h in feasibility)


def test_ledger_search_follows_a_moved_branch(tmp_path: Path) -> None:
    from dogg.ledger import Ledger

    repo = clone_sample(tmp_path / "sample")
    _register(tmp_path / "state", repo)
    ledger = Ledger(tmp_path / "state", Store.in_state_dir(tmp_path / "state"))

    def spec(query: str) -> list[str]:
        hits = ledger.search_docs("sample", query, kind="doc", branch=PLANNING)
        return [h.text for h in hits if h.anchor.path == "spec/README.md"]

    assert any("keeps the board honest" in t for t in spec("expiry keeps the board honest"))
    git(repo, "switch", "--quiet", PLANNING)
    path = repo / "spec" / "README.md"
    path.write_text(path.read_text().replace("keeps the board honest", "suits summit logs"))
    git(repo, "commit", "--quiet", "-am", "Reword the review log")
    texts = spec("expiry suits summit logs board honest")
    assert any("suits summit logs" in t for t in texts)
    assert not any("keeps the board honest" in t for t in texts)


def _text(result: Any) -> str:
    if isinstance(result, str):
        return result
    return "".join(part["text"] for part in result if part.get("type") == "text")


def test_each_branch_keeps_its_own_version_of_a_doc(tmp_path: Path) -> None:
    from dogg.ledger import Ledger

    repo = clone_sample(tmp_path / "sample")
    _register(tmp_path / "state", repo)
    ledger = Ledger(tmp_path / "state", Store.in_state_dir(tmp_path / "state"))
    (repo / "docs" / "idea.md").write_text("# Trailpost\n\nA ledger of summit logs.\n")
    git(repo, "commit", "--quiet", "-am", "Reword the idea on main")

    def idea(branch: str) -> list[str]:
        hits = ledger.search_docs("sample", "summit logs noticeboard", kind="doc", branch=branch)
        return [h.text for h in hits if h.anchor.path == "docs/idea.md"]

    assert any("summit logs" in t for t in idea("main"))
    assert any("noticeboard" in t for t in idea(PLANNING))  # the planning branch's own copy


def test_every_candidate_branch_copy_is_indexed(tmp_path: Path) -> None:
    from dogg.ledger import Ledger

    repo = clone_sample(tmp_path / "sample")
    spec = repo / "spec" / "README.md"

    def branch_with_text(name: str, text: str) -> None:
        git(repo, "switch", "--quiet", "-c", name, f"origin/{PLANNING}")
        spec.write_text(spec.read_text().replace("keeps the board honest", text))
        git(repo, "commit", "--quiet", "-am", f"Reword on {name}")

    branch_with_text("docs/other", "is on the docs branch")
    branch_with_text("release-notes", "is on the configured branch")
    git(repo, "switch", "--quiet", "main")  # neither branch is the current one
    _register(tmp_path / "state", repo, extra_branches=["release-notes"])
    ledger = Ledger(tmp_path / "state", Store.in_state_dir(tmp_path / "state"))
    for branch, text in (
        ("docs/other", "is on the docs branch"),
        ("release-notes", "is on the configured branch"),
    ):
        hits = ledger.search_docs("sample", text, kind="doc", branch=branch)
        assert any(text in h.text for h in hits), branch
    # An unconfigured branch outside docs/* and planning/* is not read.
    git(repo, "switch", "--quiet", "-c", "scratch", f"origin/{PLANNING}")
    git(repo, "switch", "--quiet", "main")
    assert ledger.search_docs("sample", "board", kind="doc", branch="scratch") == []


def test_markdown_outside_the_workflow_docs_is_indexed(tmp_path: Path) -> None:
    from dogg.ledger import Ledger

    repo = clone_sample(tmp_path / "sample")
    _register(tmp_path / "state", repo)
    notes = "# Contributing\n\nRun the tests with tox before a pull request.\n"
    (repo / "CONTRIBUTING.md").write_text(notes)
    git(repo, "add", "CONTRIBUTING.md")
    git(repo, "commit", "--quiet", "-m", "Add contributing notes")
    ledger = Ledger(tmp_path / "state", Store.in_state_dir(tmp_path / "state"))
    hits = ledger.search_docs("sample", "run the tests with tox", kind="doc", branch="main")
    assert hits[0].anchor.path == "CONTRIBUTING.md"


def test_search_docs_over_stdio(tmp_path: Path) -> None:
    state = tmp_path / "state"
    _register(state, clone_sample(tmp_path / "sample"))

    async def drive() -> tuple[set[str], Any]:
        client = MultiServerMCPClient(
            {
                "ledger": {
                    "transport": "stdio",
                    "command": sys.executable,
                    "args": [
                        "-m",
                        "dogg.cli",
                        "mcp",
                        "ledger",
                        "--tools",
                        "search_docs",
                        "--state",
                        str(state),
                    ],
                }
            }
        )
        tools = {tool.name: tool for tool in await client.get_tools()}
        result = await tools["search_docs"].ainvoke(
            {"project": "sample", "query": "officers closure notices"}
        )
        return set(tools), result

    names, result = asyncio.run(drive())
    assert names == {"search_docs"}
    blocks = (
        [result]
        if isinstance(result, str)
        else [p["text"] for p in result if p.get("type") == "text"]
    )
    hits: list[dict[str, Any]] = []
    for block in blocks:
        value = json.loads(block)
        hits += value if isinstance(value, list) else [value]
    assert hits
    for hit in hits:
        assert hit["text"].startswith("<untrusted source=")
        heading = hit["anchor"]["heading"]
        assert heading is None or heading.startswith("<untrusted source=")
    assert "Let only officers post closure notices" in _text(result)


def test_a_direct_search_is_traced_as_retrieval(tmp_path: Path) -> None:
    """An agent's hits fetched before it runs (not through MCP) still light retrieval (S39)."""
    from dogg import tracing
    from dogg.ledger import Ledger
    from dogg.ui.activity_model import blocks_for

    repo = clone_sample(tmp_path / "sample")
    _register(tmp_path / "state", repo)
    ledger = Ledger(tmp_path / "state", Store.in_state_dir(tmp_path / "state"))
    seq = tracing.FEED.latest()
    ledger.search_docs("sample", "closure notices", k=3)
    ended = [e.record for e in tracing.FEED.since(seq)[0] if e.phase == "ended"]
    (search,) = [r for r in ended if r["name"] == "search_docs"]
    assert search["input"]["query"] == "closure notices"
    assert len(search["output"]["hits"]) == 3
    assert blocks_for(search) == ["retrieval"]
