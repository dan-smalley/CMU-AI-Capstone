"""The `dogg` command (spec §15)."""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date
from pathlib import Path
from typing import Annotated, Any

import typer
import uvicorn

from dogg import __version__, reachability
from dogg.api.app import HOST, PORT, create_app
from dogg.api.service import ServiceError, Services
from dogg.backends.pacing import Pacing, configure_pacing
from dogg.config import (
    CONFIG_FILENAME,
    Config,
    ConfigError,
    load_config,
    load_optional_config,
    parse_config,
    project_sources,
)
from dogg.evals import UnknownSuiteError, run_suite, write_result
from dogg.examples import example_text
from dogg.secrets import Redactor
from dogg.state import ensure_state_dir
from dogg.tracing.setup import KEY_NAMES, setup_tracing, shutdown_tracing

app = typer.Typer(no_args_is_help=True, add_completion=False, help="dogg.foo")
config_app = typer.Typer(no_args_is_help=True, help="Check and inspect dogg.toml.")
app.add_typer(config_app, name="config")
project_app = typer.Typer(no_args_is_help=True, help="Add projects.")
app.add_typer(project_app, name="project")
mcp_app = typer.Typer(no_args_is_help=True, help="Run an MCP server on stdio for an agent.")
app.add_typer(mcp_app, name="mcp")


def _version_callback(value: bool) -> None:
    if value:
        typer.echo(f"dogg {__version__}")
        raise typer.Exit()


@app.callback()
def main(
    version: Annotated[
        bool,
        typer.Option("--version", callback=_version_callback, is_eager=True, help="Show version."),
    ] = False,
) -> None:
    """dogg.foo: gates a project's workflow on its decisions and review threads."""


@app.command()
def init(
    path: Annotated[
        Path | None,
        typer.Option(help="Where to write the config. Default: $DOGG_CONFIG, else ./dogg.toml."),
    ] = None,
) -> None:
    """Write dogg.toml from the example and create the state dir."""
    # Expanded the same way find_config() expands it, so init and lookup agree on the path.
    target = (path or Path(os.environ.get("DOGG_CONFIG") or CONFIG_FILENAME)).expanduser()
    text = example_text()
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        # "x" creates the file only if it is absent, so a file that appears meanwhile survives.
        with target.open("x", encoding="utf-8") as handle:
            handle.write(text)
    except FileExistsError:
        typer.echo(f"{target} already exists; left it untouched.")
        try:
            config = load_config(target)
        except ConfigError as exc:
            typer.echo(f"error: {exc}", err=True)
            raise typer.Exit(1) from exc
    else:
        typer.echo(f"Wrote {target}.")
        config = parse_config(text, source=target.resolve())
    state = ensure_state_dir(config)
    typer.echo(f"State dir: {state}")


@config_app.command("check")
def config_check(
    online: Annotated[
        bool,
        typer.Option("--online", help="Also check the Langfuse keys and send one span."),
    ] = False,
    path: Annotated[Path | None, typer.Option(help="Check this file instead.")] = None,
) -> None:
    """Validate dogg.toml and report which backends, executors and trace sinks are reachable."""
    try:
        config = load_config(path.expanduser() if path else None)
    except ConfigError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(1) from exc
    typer.echo(f"{config.source}: valid")
    langfuse, client = reachability.check_langfuse(config, online)
    sent = False
    if client is not None:
        try:
            reachability.send_check_span(config, client)
            sent = True
        except Exception as exc:  # the keys were accepted, but the span never showed up
            reason = Redactor.from_env(KEY_NAMES).text(str(exc) or type(exc).__name__)
            langfuse = reachability.Reach(
                langfuse.what,
                langfuse.name,
                langfuse.kind,
                False,
                f"keys accepted, but the config-check span was not confirmed: {reason}",
            )
    reaches = [
        *reachability.check_backends(config),
        *reachability.check_executors(config),
        langfuse,
    ]
    for reach in reaches:
        mark = "ok  " if reach.reachable else "--  "
        typer.echo(
            f"{mark}{reach.what} {reach.name} ({reach.kind}): "
            f"{'reachable' if reach.reachable else 'unreachable'}, {reach.reason}"
        )
    from dogg.retrieval.index import embedder_available

    typer.echo(
        "retrieval: hybrid"
        if embedder_available()
        else "retrieval: BM25 only (embedding model not cached)"
    )
    if sent:
        typer.echo("Langfuse confirmed the config-check span.")


def _optional_config() -> Config | None:
    try:
        return load_optional_config()
    except ConfigError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(1) from exc


@contextmanager
def _services() -> Iterator[Services]:
    """Services for the configured state dir, with tracing on while they run (spec §13)."""
    config = _optional_config()
    state = ensure_state_dir(config)
    setup_tracing(config or Config(), state)
    replay = (config or Config()).replay
    configure_pacing(Pacing(replay.pace, replay.agent_call, replay.tool_call, replay.max_wait))
    try:
        if config is None:
            yield Services(state)
        else:
            from dogg.agents.decision import decision_factory
            from dogg.agents.reviewer import reviewer_factory
            from dogg.agents.triage import context_factory
            from dogg.graph.build import build_factory

            yield Services(
                state,
                triage=context_factory(config, state),
                build=build_factory(config, state),
                # Without a reviewer role, step 10 is marked done by hand.
                reviewer=reviewer_factory(config, state) if config.roles.get("reviewer") else None,
                decision=decision_factory(config, state) if config.roles.get("decision") else None,
                doc_overrides={p.id: p.docs for p in config.projects},
                # Relative to the config file, as every path in it is.
                project_ids={config.resolve_path(p.path).resolve(): p.id for p in config.projects},
                project_sources={p.id: project_sources(p) for p in config.projects},
                project_branches={p.id: p.branches for p in config.projects},
                activity_linger=config.ui.activity_linger,
            )
    finally:
        shutdown_tracing()


def _describe(pending: dict[str, Any] | None) -> None:
    if pending:
        typer.echo(f"Waiting at {pending['gate']}: {pending['title']}")


@project_app.command("add")
def project_add(
    path: Path,
    step: Annotated[int | None, typer.Option(help="Start here instead of asking.")] = None,
) -> None:
    """Add an existing repo, infer its step and ask you to confirm it."""
    with _services() as services:
        try:
            inferred = services.add_project(path).inferred_step
            chosen = step
            if chosen is None:
                chosen = typer.prompt("Current step", default=inferred, type=int)
            result = services.add_project(path, step=chosen)
        except ServiceError as exc:
            typer.echo(f"error: {exc}", err=True)
            raise typer.Exit(1) from exc
    typer.echo(f"Added {result.project_id} at step {chosen} (inferred {inferred}).")
    _describe(result.pending)


@app.command()
def serve() -> None:
    """Run the inbox and the API on 127.0.0.1:7420. It binds to nothing else."""
    with _services() as services:
        uvicorn.run(create_app(services, inbox=True), host=HOST, port=PORT)


@app.command("eval")
def run_eval(
    suite: str,
    backend: Annotated[str, typer.Option(help="The backend to report against.")] = "replay",
    out: Annotated[Path, typer.Option(help="Where results go.")] = Path("eval"),
) -> None:
    """Run an eval suite and write its results. Exits 1 when the target is missed."""
    try:
        result = run_suite(suite, backend)
    except UnknownSuiteError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(1) from exc
    target = write_result(result, out, date.today())
    typer.echo(f"{suite}: {'target met' if result.passed else 'TARGET MISSED'}, {result.metrics}")
    if suite == "boundary":
        from dogg.evals.boundary import format_table

        typer.echo(format_table(result))
    typer.echo(f"Wrote {target}")
    if not result.passed:
        raise typer.Exit(1)


def _tool_list(tools: str) -> list[str]:
    return [t.strip() for t in tools.split(",") if t.strip()]


def _state_for_mcp(state: Path | None) -> Path:
    """The state dir: `--state`, or the usual lookup. Agents' CLIs start servers in an empty
    working directory with a reduced environment, so backends pass `--state` explicitly."""
    return ensure_state_dir(_optional_config()) if state is None else state.expanduser().resolve()


@mcp_app.command("github")
def mcp_github(
    project: Annotated[str, typer.Option(help="The project's ID.")],
    tools: Annotated[str, typer.Option(help="Comma-separated tools to register.")],
    state: Annotated[Path | None, typer.Option(help="The state dir.")] = None,
    fixtures: Annotated[
        Path | None, typer.Option(help="Where recorded threads and issues live.")
    ] = None,
) -> None:
    """github-mcp on the project's local source, with only the named tools."""
    from dogg.mcp_servers.github.server import build_server
    from dogg.mcp_servers.github.source import DEFAULT_FIXTURES, LocalSource
    from dogg.store import Store

    state_dir = _state_for_mcp(state)
    store = Store.in_state_dir(state_dir)
    record = store.get_project(project)
    store.close()
    if record is None:
        typer.echo(f"error: no project named {project!r} in {state_dir}", err=True)
        raise typer.Exit(1)
    source = LocalSource(record, state_dir, fixtures=fixtures or DEFAULT_FIXTURES)
    try:
        server = build_server(source, _tool_list(tools))
    except ValueError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(1) from exc
    server.run("stdio")


@mcp_app.command("executor")
def mcp_executor(
    tools: Annotated[str, typer.Option(help="Comma-separated tools to register.")],
    state: Annotated[Path | None, typer.Option(help="The state dir.")] = None,
) -> None:
    """executor-mcp, with only the named tools."""
    from dogg.executors.base import RunStore
    from dogg.mcp_servers.executor.server import build_server

    try:
        server = build_server(RunStore(_state_for_mcp(state)), _tool_list(tools))
    except ValueError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(1) from exc
    server.run("stdio")


@mcp_app.command("ledger")
def mcp_ledger(
    tools: Annotated[
        str | None, typer.Option(help="Comma-separated tools to register. Default: all.")
    ] = None,
    state: Annotated[Path | None, typer.Option(help="The state dir.")] = None,
) -> None:
    """ledger-mcp, with only the named tools."""
    from dogg.ledger import Ledger
    from dogg.mcp_servers.ledger.server import build_server
    from dogg.store import Store

    state_dir = _state_for_mcp(state)
    try:
        server = build_server(
            Ledger(state_dir, Store.in_state_dir(state_dir)),
            None if tools is None else _tool_list(tools),
        )
    except ValueError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(1) from exc
    server.run("stdio")


if __name__ == "__main__":  # pragma: no cover
    app()
