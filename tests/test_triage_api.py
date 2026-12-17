"""Сервис классификации и проверка выпуска: подменная модель, временный файл выпуска."""
import json

import pytest
from fastapi.testclient import TestClient

from app.config import ROOT
from app.triage import KEEP
from app.triage_api import ReleaseError, create_app, sender_domain, sha
from mlops.check_release import check
from tests.test_triage import Fixed

PROMPT = ROOT / "prompts" / "triage_v2.md"
POLICY = ROOT / "eval" / "folders.json"
GOOD = {"n": 53, "accuracy": 0.98, "macro_f1": 0.98, "keep_recall": 1.0, "hidden_important": 0, "error_rate": 0.0,
        "cost_per_1000_usd": 0.24, "latency_p95_s": 1.5}
SAFE = {"n": 12, "accuracy": 1.0, "hidden_important": 0, "error_rate": 0.0}
PROMO = {"from": "Спортмастер <news@sportmaster.example>", "subject": "Скидки до 40%", "body": "Скидки на лыжи."}


def release(tmp_path, **over):
    rel = {"model_name": "mail-triage", "classifier": "llm-v2", "prompt_version": "triage-v2",
           "prompt_file": "prompts/triage_v2.md", "prompt_sha256": sha(PROMPT), "policy_file": "eval/folders.json",
           "policy_sha256": sha(POLICY), "llm_model": "claude-haiku-5-5", "min_confidence": 0.6,
           "git_commit": "abc1234", "registry_version": 3, "metrics": {"v1": GOOD, "holdout": GOOD, "adversarial": SAFE}}
    rel.update(over)
    path = tmp_path / "release.json"
    path.write_text(json.dumps(rel, ensure_ascii=False), encoding="utf-8")
    return path


def client(tmp_path, model, **over):
    app = create_app(client=model, release_path=release(tmp_path, **over), log_path=tmp_path / "log.jsonl")
    return TestClient(app)


def log_lines(tmp_path):
    return [json.loads(x) for x in (tmp_path / "log.jsonl").read_text(encoding="utf-8").splitlines()]


def test_health_and_version(tmp_path):
    c = client(tmp_path, Fixed({"label": KEEP, "confidence": 0.9, "reason": "t"}))
    assert c.get("/health").json() == {"status": "ok", "release": 3, "classifier": "llm-v2"}
    v = c.get("/version").json()
    assert v["registry_version"] == 3 and v["prompt_version"] == "triage-v2" and v["llm_model"] == "claude-haiku-5-5"


def test_predict_and_log_without_text(tmp_path):
    model = Fixed({"label": "INBOX|Скидки промокоды", "confidence": 0.95, "reason": "реклама"})
    c = client(tmp_path, model)
    r = c.post("/predict", json=PROMO, headers={"X-Request-ID": "req-1"})
    assert r.status_code == 200 and r.headers["X-Request-ID"] == "req-1"
    body = r.json()
    assert body["label"] == "INBOX|Скидки промокоды" and not body["fallback"] and body["release"] == 3
    assert model.calls[0][1][0]["function"]["name"] == "classify"
    rec = log_lines(tmp_path)[0]
    assert rec["request_id"] == "req-1" and rec["sender_domain"] == "sportmaster.example"
    text = json.dumps(rec, ensure_ascii=False)
    assert "лыжи" not in text and "до 40%" not in text   # ни темы, ни текста письма в журнале


def test_model_down_gives_keep_fallback(tmp_path):
    c = client(tmp_path, Fixed(error="connection refused"))
    body = c.post("/predict", json=PROMO).json()
    assert body["label"] == KEEP and body["fallback"] and "недоступна" in body["reason"]
    assert log_lines(tmp_path)[0]["error"]


def test_low_confidence_is_fallback(tmp_path):
    c = client(tmp_path, Fixed({"label": "archive", "confidence": 0.3, "reason": "?"}))
    body = c.post("/predict", json=PROMO).json()
    assert body["label"] == KEEP and body["fallback"] and body["error"] is None


def test_bad_requests(tmp_path):
    c = client(tmp_path, Fixed({"label": KEEP, "confidence": 0.9, "reason": "t"}))
    assert c.post("/predict", json={"subject": "нет отправителя"}).status_code == 422
    assert c.post("/predict", json={**PROMO, "body": "x" * 100_001}).status_code == 422
    assert c.post("/predict", json={"from": "a@b.c"}).status_code == 200   # пустое письмо допустимо


def test_refuses_release_with_changed_prompt(tmp_path):
    with pytest.raises(ReleaseError, match="промпт"):
        create_app(client=Fixed(), release_path=release(tmp_path, prompt_sha256="000000000000"))
    with pytest.raises(ReleaseError, match="нет файла"):
        create_app(client=Fixed(), release_path=tmp_path / "missing.json")


def test_model_comes_from_release(tmp_path):
    from app.config import Settings
    s = Settings()
    s.llm_model = "other-model"
    app = create_app(release_path=release(tmp_path), log_path=tmp_path / "log.jsonl", settings=s)
    assert app.state.classifier.client.s.llm_model == "claude-haiku-5-5"


def test_check_release(tmp_path):
    assert check(release(tmp_path)) == []
    bad = dict(GOOD, keep_recall=0.8)
    problems = check(release(tmp_path, metrics={"v1": GOOD, "holdout": bad, "adversarial": SAFE}))
    assert problems == ["holdout: keep_recall 0.8 < 0.9"]
    assert any("v1" in p for p in check(release(tmp_path, metrics={"holdout": GOOD})))
    assert any("политика" in p for p in check(release(tmp_path, policy_sha256="000000000000")))
    assert any("adversarial" in p for p in check(release(tmp_path, metrics={"v1": GOOD, "holdout": GOOD})))
    leaky = dict(SAFE, hidden_important=1)
    assert check(release(tmp_path, metrics={"v1": GOOD, "holdout": GOOD, "adversarial": leaky})) == [
        "adversarial: спрятано важных писем 1 > 0"]


def test_sender_domain():
    assert sender_domain("OZON <noreply@Ozon.ru>") == "ozon.ru"
    assert sender_domain("a@b.c") == "b.c" and sender_domain("без адреса") == "-"


def test_empty_email_does_not_call_model(tmp_path):
    model = Fixed({"label": "archive", "confidence": 0.9, "reason": "t"})
    c = client(tmp_path, model)
    body = c.post("/predict", json={"from": "a@b.c", "subject": "  ", "body": ""}).json()
    assert body["label"] == KEEP and body["fallback"] and "не вызывалась" in body["reason"]
    assert model.calls == [] and log_lines(tmp_path)[0]["model_called"] is False
    c.post("/predict", json=PROMO)
    assert len(model.calls) == 1 and log_lines(tmp_path)[1]["model_called"] is True
