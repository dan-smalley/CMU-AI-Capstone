"""ledger-mcp: the ledger's reads and local writes as stdio tools (spec §6.1).

Writes default to `dry_run=True`.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Literal

from mcp.server.fastmcp import FastMCP

from dogg.agents.untrusted import label
from dogg.config import load_optional_config
from dogg.ledger import Ledger, WriteOutcome
from dogg.mcp_servers import check_tools
from dogg.models import Decision, DecisionAnswer, DocRef, GateStatus, RetrievedPassage
from dogg.state import ensure_state_dir
from dogg.store import Store

TOOLS = frozenset(
    {
        "list_decisions",
        "get_decision",
        "get_gate_status",
        "list_docs",
        "record_decision",
        "add_decision",
        "set_doc_lifecycle",
        "search_docs",
    }
)


def labelled_passage(hit: RetrievedPassage) -> RetrievedPassage:
    """The passage with its text and heading inside untrusted labels (S17)."""
    source = f"{hit.anchor.branch}:{hit.doc}"
    heading = hit.anchor.heading
    anchor = hit.anchor.model_copy(
        update={"heading": label(f"{source}:heading", heading) if heading else None}
    )
    return hit.model_copy(update={"text": label(source, hit.text), "anchor": anchor})


_SAFE_KEY = re.compile(r"[A-Za-z0-9]{1,8}\Z")


def labelled_decision(decision: Decision) -> Decision:
    """The decision with its doc text (question, options, answer text) inside untrusted labels
    (S17). IDs and gates stay plain: code checks those. An option key stays plain only when it
    is a short key like `a` or `b2`; any other key, and a recommendation or answer naming one,
    is free text and is labelled too."""
    source = f"decision:{decision.id}"

    def wrap(part: str, text: str | None) -> str | None:
        return label(f"{source}:{part}", text) if text else text

    keys = {o.key for o in decision.options}

    def key(value: str | None) -> str | None:
        """One label per key text, so a key reads the same in every field that names it."""
        if value is None or (_SAFE_KEY.match(value) and value in keys):
            return value
        return wrap("key", value)

    options = [
        o.model_copy(
            update={
                "key": o.key if _SAFE_KEY.match(o.key) else wrap("key", o.key),
                "label": wrap(f"option:{i}", o.label),
                "ramifications": wrap(f"option:{i}:ramifications", o.ramifications),
            }
        )
        for i, o in enumerate(decision.options)
    ]
    answer = decision.answer
    if answer is not None:
        answer = answer.model_copy(
            update={
                "option": key(answer.option),
                "write_in": wrap("write_in", answer.write_in),
                "note": wrap("note", answer.note),
            }
        )
    # A recommendation is normally an option key, which code checks; any other text is doc
    # text like the rest.
    return decision.model_copy(
        update={
            "recommendation": key(decision.recommendation),
            "question": wrap("question", decision.question),
            "decide_by_raw": wrap("decide_by", decision.decide_by_raw),
            "options": options,
            "answer": answer,
        }
    )


def build_server(ledger: Ledger, tools: Iterable[str] | None = None) -> FastMCP:
    """The ledger's tools; with `tools`, only those are registered (spec §6.5)."""
    wanted = check_tools(TOOLS if tools is None else tools, TOOLS)
    server = FastMCP("ledger")

    @server.tool()
    def list_decisions(
        project: str, status: str | None = None, gate: str | None = None, family: str | None = None
    ) -> list[Decision]:
        """A project's decisions, read fresh from its repo. Doc text is labelled (S17)."""
        found = ledger.list_decisions(project, status=status, gate=gate, family=family)
        return [labelled_decision(d) for d in found]

    @server.tool()
    def get_decision(project: str, id: str) -> Decision:
        """One decision by ID. Doc text is labelled (S17)."""
        return labelled_decision(ledger.get_decision(project, id))

    @server.tool()
    def get_gate_status(project: str, gate: str) -> GateStatus:
        """Whether a gate passes on decisions and approvals, and what blocks it."""
        return ledger.get_gate_status(project, gate)

    @server.tool()
    def list_docs(project: str) -> list[DocRef]:
        """A project's docs on every branch dogg.foo reads."""
        return ledger.list_docs(project)

    @server.tool()
    def search_docs(
        project: str,
        query: str,
        k: int = 8,
        branch: str | None = None,
        kind: Literal["doc", "issue"] | None = None,
    ) -> list[RetrievedPassage]:
        """Search the project's docs and issues; `kind` narrows to "doc" or "issue"."""
        hits = ledger.search_docs(project, query, k=k, branch=branch, kind=kind)
        return [labelled_passage(h) for h in hits]

    @server.tool()
    def record_decision(
        project: str, id: str, answer: DecisionAnswer, dry_run: bool = True
    ) -> WriteOutcome:
        """Record an answer as a `Record <id>: …` commit. A dry run returns the diff."""
        return ledger.record_decision(
            project, answer.model_copy(update={"decision_id": id}), dry_run=dry_run
        )

    @server.tool()
    def add_decision(
        project: str, decision: Decision, doc: str, dry_run: bool = True
    ) -> WriteOutcome:
        """Add a proposed decision to a doc as an `Add <id>: …` commit."""
        return ledger.add_decision(project, decision, doc, dry_run=dry_run)

    @server.tool()
    def set_doc_lifecycle(
        project: str,
        doc: str,
        lifecycle: Literal["draft", "agreed", "superseded", "retired"],
        superseded_by: str | None = None,
        dry_run: bool = True,
    ) -> WriteOutcome:
        """Write a doc's status line (S26). `agreed` commits as `Approve <path>`."""
        return ledger.set_doc_lifecycle(
            project, doc, lifecycle, superseded_by=superseded_by, dry_run=dry_run
        )

    for name in TOOLS - wanted:
        server.remove_tool(name)
    return server


def main() -> None:
    state = ensure_state_dir(load_optional_config())
    build_server(Ledger(state, Store.in_state_dir(state))).run("stdio")


if __name__ == "__main__":  # pragma: no cover
    main()
