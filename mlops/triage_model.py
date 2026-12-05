"""Классификатор писем как модель MLflow (pyfunc, «модель из кода»).

Этот файл логируется в реестр вместе с артефактами: release.json (какая версия и с какими настройками),
политика папок и текст промпта. Загрузка:  mlflow.pyfunc.load_model("models:/mail-triage@champion").
Ключ модели берётся из окружения (.env) в момент загрузки и в реестр не попадает.
"""
from __future__ import annotations

import json
from pathlib import Path

import mlflow
from mlflow.pyfunc import PythonModel


class TriageModel(PythonModel):
    def load_context(self, context):
        from app.config import Settings
        from app.llm import OpenAICompatClient
        from app.mail.policy import MailPolicy
        from app.triage import labels_from_policy
        from app.triage.llm import LLMClassifier
        from app.triage.rules import RulesClassifier

        self.release = json.loads(Path(context.artifacts["release"]).read_text(encoding="utf-8"))
        labels = labels_from_policy(MailPolicy.load(context.artifacts["policy"]))
        if self.release["classifier"] == "rules-v1":
            self.classifier = RulesClassifier(labels)
            return
        prompt = Path(context.artifacts["prompt"]).read_text(encoding="utf-8")
        settings = Settings.from_env()
        settings.llm_model = self.release["llm_model"]   # модель из выпуска, а не из окружения
        self.classifier = LLMClassifier(OpenAICompatClient(settings), labels, self.release["llm_model"],
                                        prompt_version=self.release["prompt_version"],
                                        min_confidence=self.release["min_confidence"], prompt_text=prompt)

    def predict(self, context, model_input, params=None):
        """На входе письма (список словарей или DataFrame с полями Email), на выходе метки."""
        from app.models import Email

        rows = model_input.to_dict("records") if hasattr(model_input, "to_dict") else list(model_input)
        out = []
        for row in rows:
            p = self.classifier.predict(Email.model_validate(row))
            out.append({"label": p.label, "confidence": p.confidence, "reason": p.reason, "error": p.error,
                        "version": p.version})
        return out


mlflow.models.set_model(TriageModel())
