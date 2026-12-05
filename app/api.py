"""HTTP API (FastAPI).

    uvicorn app.api:create_app --factory --port 8000
"""
from __future__ import annotations

from datetime import date
from typing import Literal

from fastapi import FastAPI, HTTPException, Query

from .config import Settings
from .llm import OpenAICompatClient
from .models import Email
from .planner import build_plan
from .service import TaskService, policy_for


def create_app(service: TaskService | None = None) -> FastAPI:
    if service is None:
        settings = Settings.from_env()
        service = TaskService(settings, OpenAICompatClient(settings), policy=policy_for(settings))
    app = FastAPI(title="Mail task agent", version=service.settings.version_id())
    app.state.service = service

    @app.get("/health")
    def health() -> dict:
        return {"status": "ok"}

    @app.get("/version")
    def version() -> dict:
        s = service.settings
        return {"version": s.version_id(), "prompt_version": s.prompt_version, "model": s.llm_model,
                "thinking": s.llm_thinking}

    @app.post("/emails/process")
    def process(email: Email) -> dict:
        result = service.process(email)
        if result.error:
            raise HTTPException(status_code=503, detail={"request_id": result.request_id, "error": result.answer})
        return {"request_id": result.request_id, "version": result.version, "answer": result.answer,
                "proposals": result.proposals, "stopped_by_limit": result.stopped_by_limit,
                "tokens": result.total_tokens, "seconds": result.seconds}

    @app.get("/actions/pending")
    def pending() -> list[dict]:
        return service.store.pending()

    @app.post("/actions/{action_id}/approve")
    def approve(action_id: int) -> dict:
        try:
            task = service.store.approve(action_id)
        except KeyError as e:
            raise HTTPException(404, str(e)) from e
        except ValueError as e:
            raise HTTPException(409, str(e)) from e
        service.log({"event": "approve", "action_id": action_id, "task_id": task.get("id")})
        return task

    @app.post("/actions/{action_id}/reject")
    def reject(action_id: int) -> dict:
        try:
            service.store.reject(action_id)
        except KeyError as e:
            raise HTTPException(404, str(e)) from e
        service.log({"event": "reject", "action_id": action_id})
        return {"action_id": action_id, "status": "rejected"}

    @app.get("/tasks")
    def tasks(status: Literal["open", "done", "all"] = "open") -> list[dict]:
        return service.store.list_tasks(status=None if status == "all" else status)

    @app.get("/plan")
    def plan(period: Literal["day", "week", "month"] = "week", today: date | None = Query(None)) -> dict:
        return build_plan(service.store, period, today or date.today())

    return app

