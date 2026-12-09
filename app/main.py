"""FastAPI application factory and entry point."""

from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.agent.assistant import ReservationAssistant
from app.api.routes import router
from app.core.config import AppConfig, configure_logging
from app.knowledge.documents import load_knowledge_documents
from app.knowledge.retriever import KnowledgeRetriever
from app.storage.repository import StateRepository


def create_app(assistant: ReservationAssistant | None = None) -> FastAPI:
    """Construct the FastAPI app backed by the shared ReservationAssistant service."""
    config = AppConfig.from_env()
    logger = configure_logging(config.log_level)

    if assistant is None:
        documents = load_knowledge_documents(config.kb_path)
        repository = StateRepository(state_path=config.state_path)
        retriever = KnowledgeRetriever(documents=documents, kb_path=config.kb_path)
        assistant = ReservationAssistant(
            repository=repository,
            retriever=retriever,
            logger=logger,
        )

    application = FastAPI(
        title="AITELOR Reservation Assistant",
        version="0.1.0",
        description="Controlled AI restaurant reservation assistant with tenant isolation.",
    )
    application.state.assistant = assistant
    application.state.app_env = config.app_env
    application.include_router(router)

    @application.exception_handler(Exception)
    async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
        # Never expose internal exception traces, tokens, or secrets in HTTP responses.
        logger.error(
            "event=unhandled_error path=%s error_type=%s", request.url.path, type(exc).__name__
        )
        return JSONResponse(
            status_code=500,
            content={"detail": "Internal server error."},
        )

    return application


app = create_app()
