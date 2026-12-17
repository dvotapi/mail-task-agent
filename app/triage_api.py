"""HTTP-сервис классификатора писем: письмо -> папка, архив или keep.

    uvicorn app.triage_api:create_app --factory --port 8001

Какую версию обслуживать, задаёт config/release.json (его пишет конвейер mlops при выпуске и откате).
При запуске сервис сверяет хеши промпта и политики папок с выпуском и не стартует, если они разошлись:
в работе может быть только та версия, которая прошла quality gate.

Журнал запросов: logs/triage_requests.jsonl. Текст и тема письма в журнал не пишутся,
только длины, домен отправителя и результат.
"""
from __future__ import annotations

import hashlib
import json
import os
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

from fastapi import FastAPI, Request, Response
from pydantic import BaseModel, Field

from .config import ROOT, Settings
from .llm import LLMClient, OpenAICompatClient
from .mail.policy import MailPolicy
from .models import Email
from .triage import KEEP, Prediction, labels_from_policy
from .triage.llm import LLMClassifier
from .triage.rules import RulesClassifier

RELEASE = ROOT / "config" / "release.json"
DEFAULT_POLICY = "eval/folders.json"
MAX_BODY_CHARS = 100_000


class ReleaseError(RuntimeError):
    pass


class TriageRequest(BaseModel):
    sender: str = Field(..., alias="from", min_length=1, max_length=500)
    subject: str = Field("", max_length=2000)
    body: str = Field("", max_length=MAX_BODY_CHARS)
    attachments: list[str] = Field(default_factory=list, max_length=100)
    id: str | None = Field(None, max_length=500)
    date: datetime | None = None

    model_config = {"populate_by_name": True}

    def to_email(self, request_id: str) -> Email:
        return Email.model_validate({"id": self.id or request_id, "date": self.date or datetime.now(),
                                     "from": self.sender, "subject": self.subject,
                                     "body": self.body or "(пустое письмо)", "attachments": self.attachments})


class TriageResponse(BaseModel):
    request_id: str
    label: str
    confidence: float
    reason: str
    fallback: bool = Field(description="метка keep выставлена правилом безопасности (сбой или низкая уверенность)")
    error: str | None = None
    release: int | None = Field(description="номер версии в реестре MLflow")
    classifier: str
    latency_ms: int


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()[:12]


def load_release(path: Path) -> dict:
    """Прочитать выпуск и проверить, что файлы в образе совпадают с выпущенными."""
    if not path.exists():
        raise ReleaseError(f"нет файла выпуска {path}: сначала python -m mlops.pipeline run")
    release = json.loads(path.read_text(encoding="utf-8"))
    for key in ("classifier", "policy_sha256", "min_confidence"):
        if key not in release:
            raise ReleaseError(f"в выпуске нет поля {key}")
    policy = ROOT / release.get("policy_file", DEFAULT_POLICY)
    if sha(policy) != release["policy_sha256"]:
        raise ReleaseError(f"политика папок {policy.name} отличается от выпущенной")
    if release.get("prompt_file"):
        prompt = ROOT / release["prompt_file"]
        if not prompt.exists() or sha(prompt) != release["prompt_sha256"]:
            raise ReleaseError(f"промпт {release['prompt_file']} отличается от выпущенного")
    return release


def build_classifier(release: dict, client: LLMClient | None = None, settings: Settings | None = None):
    labels = labels_from_policy(MailPolicy.load(ROOT / release.get("policy_file", DEFAULT_POLICY)))
    if release["classifier"] == "rules-v1":
        return RulesClassifier(labels)
    settings = settings or Settings.from_env()
    settings.llm_model = release["llm_model"]   # модель берётся из выпуска, а не из окружения
    return LLMClassifier(client or OpenAICompatClient(settings), labels, release["llm_model"],
                         prompt_version=release["prompt_version"], min_confidence=release["min_confidence"])


class RequestLog:
    def __init__(self, path: Path):
        self.path, self.lock = path, threading.Lock()
        path.parent.mkdir(parents=True, exist_ok=True)

    def write(self, record: dict) -> None:
        line = json.dumps(record, ensure_ascii=False)
        with self.lock, self.path.open("a", encoding="utf-8") as f:
            f.write(line + "\n")


def sender_domain(sender: str) -> str:
    addr = sender.rsplit("<", 1)[-1].rstrip(">").strip()
    return addr.rsplit("@", 1)[-1].lower() if "@" in addr else "-"


def create_app(client: LLMClient | None = None, release_path: Path | None = None,
               log_path: Path | None = None, settings: Settings | None = None) -> FastAPI:
    release_path = Path(release_path or os.environ.get("TRIAGE_RELEASE") or RELEASE)
    release = load_release(release_path)
    classifier = build_classifier(release, client, settings)
    log = RequestLog(Path(log_path or os.environ.get("TRIAGE_LOG") or ROOT / "logs" / "triage_requests.jsonl"))
    started = time.strftime("%Y-%m-%dT%H:%M:%S")

    app = FastAPI(title="Mail triage", version=str(release.get("registry_version", "dev")))
    app.state.release, app.state.classifier = release, classifier

    @app.get("/health")
    def health() -> dict:
        return {"status": "ok", "release": release.get("registry_version"), "classifier": release["classifier"]}

    @app.get("/version")
    def version() -> dict:
        keys = ("registry_version", "classifier", "prompt_version", "prompt_sha256", "policy_sha256", "llm_model",
                "min_confidence", "git_commit", "published_at", "previous_version", "rolled_back_from")
        return {**{k: release.get(k) for k in keys}, "service_commit": os.environ.get("GIT_COMMIT", "dev"),
                "started_at": started}

    @app.post("/predict", response_model=TriageResponse)
    def predict(req: TriageRequest, request: Request, response: Response) -> TriageResponse:
        request_id = request.headers.get("X-Request-ID") or uuid.uuid4().hex[:16]
        response.headers["X-Request-ID"] = request_id
        start = time.perf_counter()
        empty = not (req.subject.strip() or req.body.strip() or req.attachments)
        if empty:   # пустое письмо: модель не вызываем, письмо остаётся во входящих
            p = Prediction(KEEP, 0.0, "пустое письмо: модель не вызывалась", classifier.version)
        else:
            p = classifier.predict(req.to_email(request_id))
        latency_ms = int((time.perf_counter() - start) * 1000)
        model_called = not empty and isinstance(classifier, LLMClassifier)
        fallback = p.label == KEEP and (empty or p.error is not None or p.raw_label not in (None, KEEP))
        log.write({"ts": datetime.now(timezone.utc).isoformat(timespec="seconds"), "request_id": request_id,
                   "release": release.get("registry_version"), "classifier": p.version, "label": p.label,
                   "raw_label": p.raw_label, "confidence": p.confidence, "fallback": fallback, "error": p.error,
                   "model_called": model_called,
                   "latency_ms": latency_ms, "prompt_tokens": p.prompt_tokens,
                   "completion_tokens": p.completion_tokens, "cost_usd": p.cost_usd,
                   "sender_domain": sender_domain(req.sender), "subject_len": len(req.subject),
                   "body_len": len(req.body), "attachments": len(req.attachments)})
        return TriageResponse(request_id=request_id, label=p.label, confidence=p.confidence, reason=p.reason,
                              fallback=fallback, error=p.error, release=release.get("registry_version"),
                              classifier=p.version, latency_ms=latency_ms)

    return app
