"""FastAPI backend of the Supply Chain Stress Testing app.

Serves the React UI and a small chat API. The supply chain agent runs in this
process (see ``agent/supply_chain_agent.py``); chat history is stored in Lakebase.
"""
import logging
import os
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

import mlflow
from fastapi import Depends, FastAPI, HTTPException
from fastapi.responses import RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from frontend_application.utils.agent_handler import stream_agent_response
from frontend_application.utils.app_state import app_state
from frontend_application.utils.chat_database import ChatDatabase
from frontend_application.utils.chat_history_cache import ChatHistoryCache
from frontend_application.utils.config import LLM_ENDPOINT, MLFLOW_EXPERIMENT_ID
from frontend_application.utils.data_utils import get_user_info, load_chat_history
from frontend_application.utils.dependencies import (
    get_agent,
    get_agent_semaphore,
    get_chat_db,
    get_chat_history_cache,
    get_message_handler,
)
from frontend_application.utils.message_handler import MessageHandler
from frontend_application.utils.models import ChatHistoryResponse, FeedbackRequest, FeedbackResponse, MessageRequest

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(name)s - %(levelname)s - %(message)s")
logger = logging.getLogger(__name__)

FRONTEND_DIR = Path(__file__).parent / "frontend" / "build-chat-app"
SSE_HEADERS = {"Cache-Control": "no-cache", "Connection": "keep-alive"}


def _configure_mlflow() -> None:
    """Send agent traces and feedback to the app's MLflow experiment, if configured."""
    if MLFLOW_EXPERIMENT_ID:
        mlflow.set_tracking_uri("databricks")
        mlflow.set_experiment(experiment_id=MLFLOW_EXPERIMENT_ID)
        logger.info("Tracing to MLflow experiment %s", MLFLOW_EXPERIMENT_ID)
    else:
        mlflow.tracing.disable()
        logger.info("MLFLOW_EXPERIMENT_ID not set; tracing disabled")


def _workspace_hostname() -> str:
    host = os.getenv("DATABRICKS_HOST", "")
    if not host:
        try:
            from databricks.sdk.core import Config
            host = Config().host or ""
        except Exception:  # no credentials configured (e.g. tests)
            host = ""
    return host.removeprefix("https://").removeprefix("http://").rstrip("/")


@asynccontextmanager
async def lifespan(_: FastAPI):
    _configure_mlflow()
    await app_state.startup()
    yield
    await app_state.shutdown()


app = FastAPI(title="Supply Chain Stress Testing", lifespan=lifespan)
api_app = FastAPI()


class SPAStaticFiles(StaticFiles):
    """Serve the single-page app, falling back to index.html for client-side routes."""

    async def get_response(self, path: str, scope):
        try:
            return await super().get_response(path, scope)
        except HTTPException as exc:
            if exc.status_code == 404:
                return await super().get_response("index.html", scope)
            raise


@api_app.get("/")
async def root():
    return {"message": "Supply Chain Stress Testing API is running"}


@api_app.get("/health")
async def health():
    return {"status": "ok", "database": app_state.chat_db.backend if app_state.chat_db else None}


@api_app.get("/config")
async def get_config():
    """Frontend configuration (used to build links to MLflow traces)."""
    return {
        "databricks_host": _workspace_hostname(),
        "mlflow_experiment_id": MLFLOW_EXPERIMENT_ID or "",
        "serving_endpoint_name": LLM_ENDPOINT,
    }


@api_app.post("/chat")
async def chat(
    message: MessageRequest,
    user_info: dict = Depends(get_user_info),
    chat_db: ChatDatabase = Depends(get_chat_db),
    chat_history_cache: ChatHistoryCache = Depends(get_chat_history_cache),
    message_handler: MessageHandler = Depends(get_message_handler),
    agent=Depends(get_agent),
    semaphore=Depends(get_agent_semaphore),
):
    user_id = user_info["user_id"]
    is_first_message = chat_db.is_first_message(message.session_id, user_id)
    message_handler.create_message(
        message_id=str(uuid.uuid4()), content=message.content, role="user",
        session_id=message.session_id, user_id=user_id, user_info=user_info,
        is_first_message=is_first_message,
    )
    history = await load_chat_history(message.session_id, user_id, is_first_message,
                                      chat_history_cache, chat_db)
    # The history already ends with the message just saved; send prior turns plus this one.
    prior = [{"role": m["role"], "content": m["content"]} for m in history[:-1]] if message.include_history else []
    messages = [*prior, {"role": "user", "content": message.content}]

    return StreamingResponse(
        stream_agent_response(agent, messages, message.session_id, user_id, user_info,
                              message_handler, semaphore),
        media_type="text/event-stream",
        headers=SSE_HEADERS,
    )


@api_app.get("/chats", response_model=ChatHistoryResponse)
async def get_chat_history(user_info: dict = Depends(get_user_info), chat_db: ChatDatabase = Depends(get_chat_db)):
    return chat_db.get_chat_history(user_info["user_id"])


@api_app.get("/logout")
async def logout():
    return RedirectResponse(url=f"https://{_workspace_hostname()}/login.html", status_code=303)


@api_app.get("/user-info")
async def user_info_endpoint(user_info: dict = Depends(get_user_info)):
    return user_info


@api_app.delete("/sessions/{session_id}")
async def delete_session(session_id: str, user_info: dict = Depends(get_user_info),
                         chat_db: ChatDatabase = Depends(get_chat_db)):
    try:
        return chat_db.delete_session_api(session_id, user_info["user_id"])
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@api_app.delete("/sessions")
async def delete_user_sessions(user_info: dict = Depends(get_user_info),
                               chat_db: ChatDatabase = Depends(get_chat_db)):
    try:
        return chat_db.delete_user_sessions_api(user_info["user_id"])
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@api_app.post("/rate-message")
async def rate_message(request: dict, user_info: dict = Depends(get_user_info),
                       chat_db: ChatDatabase = Depends(get_chat_db)):
    message_id, session_id, rating = request.get("message_id"), request.get("session_id"), request.get("rating")
    if not all([message_id, session_id, rating]):
        raise HTTPException(status_code=400, detail="Missing required fields")
    if rating not in ("up", "down"):
        raise HTTPException(status_code=400, detail="Rating must be 'up' or 'down'")
    if not chat_db.update_message_rating(message_id, user_info["user_id"], rating):
        raise HTTPException(status_code=500, detail="Failed to rate message")
    return {"message": "Message rated successfully"}


@api_app.delete("/rate-message")
async def delete_rating(request: dict, user_info: dict = Depends(get_user_info),
                        chat_db: ChatDatabase = Depends(get_chat_db)):
    message_id, session_id = request.get("message_id"), request.get("session_id")
    if not all([message_id, session_id]):
        raise HTTPException(status_code=400, detail="Missing required fields")
    if not chat_db.update_message_rating(message_id, user_info["user_id"], None):
        raise HTTPException(status_code=500, detail="Failed to remove rating")
    return {"message": "Rating removed successfully"}


@api_app.post("/feedback", response_model=FeedbackResponse)
async def submit_feedback(feedback: FeedbackRequest, user_info: dict = Depends(get_user_info),
                          chat_db: ChatDatabase = Depends(get_chat_db)):
    """Store the rating and, when the message has a trace, log it to MLflow as human feedback."""
    if feedback.trace_id and MLFLOW_EXPERIMENT_ID:
        try:
            mlflow.log_feedback(
                trace_id=feedback.trace_id,
                name="user_feedback",
                value=feedback.rating.value == "up",
                rationale=feedback.comment or None,
                source=mlflow.entities.AssessmentSource(
                    source_type="HUMAN", source_id=user_info.get("email") or "user"),
            )
        except Exception as e:
            logger.warning("Failed to log feedback to MLflow for trace %s: %s", feedback.trace_id, e)
    chat_db.update_message_rating(feedback.message_id, user_info["user_id"], feedback.rating.value)
    return FeedbackResponse(success=True, message="Feedback submitted successfully")


app.mount("/chat-api", api_app)
if FRONTEND_DIR.exists():
    app.mount("/", SPAStaticFiles(directory=FRONTEND_DIR, html=True))
else:
    logger.warning("Frontend build not found at %s; run `npm run build` in frontend_application/frontend", FRONTEND_DIR)
