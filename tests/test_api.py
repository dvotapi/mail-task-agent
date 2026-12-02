from fastapi.testclient import TestClient

from app.api import create_app
from app.db import TaskStore
from app.llm import LLMError, ScriptedClient, tool_call
from app.service import TaskService

EMAIL = {"id": "m1", "date": "2026-12-02T10:00:00", "from": "boss@example.com", "to": ["irina@example.com"],
         "subject": "Смета", "body": "Ирина, подготовьте смету на взрывные работы до пятницы."}


def client_with(settings, script):
    service = TaskService(settings, ScriptedClient(script), TaskStore(":memory:"))
    return TestClient(create_app(service)), service


def test_health_and_version(settings):
    c, _ = client_with(settings, [])
    assert c.get("/health").json() == {"status": "ok"}
    assert c.get("/version").json()["prompt_version"] == "v2"


def test_process_approve_plan(settings):
    c, service = client_with(settings, [
        [tool_call("propose_create_task", {"title": "Подготовить смету", "due_text": "до пятницы",
                                           "source_quote": "подготовьте смету на взрывные работы"})],
        "Предложена задача."])
    r = c.post("/emails/process", json=EMAIL)
    assert r.status_code == 200
    body = r.json()
    assert body["request_id"] and body["version"]
    action = body["proposals"][0]
    assert action["due_date"] == "2026-12-04"
    assert c.get("/tasks").json() == []                            # до подтверждения пусто
    assert c.post(f"/actions/{action['action_id']}/approve").status_code == 200
    assert c.post(f"/actions/{action['action_id']}/approve").status_code == 409
    plan = c.get("/plan", params={"period": "week", "today": "2026-12-02"}).json()
    assert list(plan["days"]) == ["2026-12-04"]
    assert service.settings.log_path and open(service.settings.log_path, encoding="utf-8").read().count("process") == 1


def test_invalid_input_does_not_call_model(settings):
    c, service = client_with(settings, [])
    r = c.post("/emails/process", json={**EMAIL, "body": ""})
    assert r.status_code == 422
    assert service.client.calls == []


def test_unknown_action_is_404(settings):
    c, _ = client_with(settings, [])
    assert c.post("/actions/999/approve").status_code == 404


def test_llm_failure_is_503(settings):
    class Down:
        def chat(self, *a, **k):
            raise LLMError("timeout")
    service = TaskService(settings, Down(), TaskStore(":memory:"))
    r = TestClient(create_app(service)).post("/emails/process", json=EMAIL)
    assert r.status_code == 503 and "request_id" in r.json()["detail"]
