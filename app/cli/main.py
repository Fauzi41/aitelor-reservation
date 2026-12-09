"""Interactive Typer CLI for chatting, evaluating, and resetting local state."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Annotated

import typer

from app.agent.assistant import ReservationAssistant
from app.auth.authentication import AuthenticationError, authenticate_token
from app.core.config import AppConfig
from app.evaluation.runner import format_evaluation_report, run_evaluations
from app.knowledge.documents import load_knowledge_documents
from app.knowledge.retriever import KnowledgeRetriever
from app.storage.repository import StateRepository

app = typer.Typer(
    help="AITELOR controlled restaurant reservation assistant CLI.",
    no_args_is_help=True,
)


def _build_assistant(state_path: Path | None, *, in_memory: bool = False) -> ReservationAssistant:
    config = AppConfig.from_env()
    resolved_state = (
        None if in_memory else (state_path if state_path is not None else config.state_path)
    )
    documents = load_knowledge_documents(config.kb_path)
    repository = StateRepository(state_path=resolved_state)
    retriever = KnowledgeRetriever(documents=documents)
    # Silence INFO trace chatter in interactive terminal output; keep WARNING+ visible.
    cli_logger = logging.getLogger("aitelor_reservation.cli")
    cli_logger.setLevel(logging.WARNING)
    return ReservationAssistant(
        repository=repository,
        retriever=retriever,
        logger=cli_logger,
    )


@app.command("chat")
def chat(
    token: Annotated[
        str,
        typer.Option("--token", "-t", help="Synthetic authentication token (token-A or token-B)."),
    ] = "token-A",
    session_id: Annotated[
        str,
        typer.Option("--session", "-s", help="Session ID scoped to the authenticated tenant."),
    ] = "cli-session",
    message: Annotated[
        str | None,
        typer.Option("--message", "-m", help="Send a single message non-interactively and exit."),
    ] = None,
    state_file: Annotated[
        Path | None,
        typer.Option("--state-file", help="Optional JSON file path for local state persistence."),
    ] = None,
    in_memory: Annotated[
        bool,
        typer.Option("--in-memory", help="Run without writing local JSON state to disk."),
    ] = False,
) -> None:
    """Start an interactive reservation chat session using the shared assistant service."""
    try:
        auth = authenticate_token(token)
    except AuthenticationError as exc:
        typer.secho(f"Authentication failed: {exc}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1) from exc

    assistant = _build_assistant(state_file, in_memory=in_memory)

    typer.echo("AITELOR Reservation Assistant\n")
    typer.echo(f"Authenticated as: Tenant {auth.tenant_id}\n")

    if message is not None:
        response = assistant.handle_message(auth, session_id, message)
        typer.echo(f"Assistant: {response.answer}")
        return

    typer.echo("Type 'exit' or 'quit' to end the session.\n")
    while True:
        try:
            user_input = typer.prompt("You")
        except (EOFError, KeyboardInterrupt, typer.Abort):
            typer.echo("\nGoodbye.")
            break

        cleaned = user_input.strip()
        if not cleaned:
            continue
        if cleaned.lower() in {"exit", "quit"}:
            typer.echo("Goodbye.")
            break

        response = assistant.handle_message(auth, session_id, cleaned)
        typer.echo(f"\nAssistant: {response.answer}\n")


@app.command("evaluate")
def evaluate(
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Emit structured JSON report instead of plain text."),
    ] = False,
) -> None:
    """Run all 27 deterministic evaluation scenarios."""
    report = run_evaluations()
    if json_output:
        typer.echo(report.model_dump_json(indent=2))
    else:
        typer.echo(format_evaluation_report(report))
    if report.total_failed > 0:
        raise typer.Exit(code=1)


@app.command("reset")
def reset(
    token: Annotated[
        str | None,
        typer.Option("--token", "-t", help="Optional token to reset only one tenant's session."),
    ] = None,
    session_id: Annotated[
        str | None,
        typer.Option("--session", "-s", help="Optional session ID (requires --token)."),
    ] = None,
    state_file: Annotated[
        Path | None,
        typer.Option("--state-file", help="Optional JSON file path for local state persistence."),
    ] = None,
) -> None:
    """Reset local synthetic session and booking state."""
    config = AppConfig.from_env()
    target_path = state_file if state_file is not None else config.state_path
    repository = StateRepository(state_path=target_path)

    if session_id is not None:
        if token is None:
            typer.secho("--token is required when resetting a specific --session.", err=True)
            raise typer.Exit(code=1)
        try:
            auth = authenticate_token(token)
        except AuthenticationError as exc:
            typer.secho(f"Authentication failed: {exc}", fg=typer.colors.RED, err=True)
            raise typer.Exit(code=1) from exc
        repository.reset_session(auth, session_id)
        typer.echo(f"Reset session '{session_id}' for Tenant {auth.tenant_id}.")
        return

    repository.reset_all()
    typer.echo("All local reservation sessions, bookings, and handoffs have been reset.")


if __name__ == "__main__":
    app()
