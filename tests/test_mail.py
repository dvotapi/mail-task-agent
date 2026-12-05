"""Действия с почтовым ящиком: клиент Fluxmail, политика папок, инструменты, исполнитель, отмена."""
import json
from datetime import datetime

import httpx
import pytest

from app.agent import run_agent
from app.db import TaskStore
from app.llm import ScriptedClient, tool_call
from app.mail.base import MailError, MailMessage
from app.mail.executor import ExecutionError, MailExecutor
from app.mail.fluxmail import FluxmailClient
from app.mail.memory import InMemoryMailbox
from app.mail.policy import MailPolicy, PolicyError
from eval.scoring import score

POLICY = MailPolicy(folders={"AI-Test|Покупки": "заказы", "AI-Test|ЖКУ": "квитанции"},
                    source_folders=["AI-Test"])


def msg(id="m1", folder="AI-Test", subject="Заказ ждёт в пункте выдачи"):
    return MailMessage(id=id, account_id="acct_1", folder=folder, sender="Маркет <noreply@market.example>",
                       to=["irina@example.com"], cc=[], subject=subject, date=datetime(2026, 12, 3, 10),
                       body="Ваш заказ доставлен в пункт выдачи.")


def box(*messages):
    return InMemoryMailbox(["AI-Test", "AI-Test|Покупки", "AI-Test|ЖКУ", "INBOX", "Удаленные"],
                           list(messages) or [msg()], account_id="acct_1")


# ---------- клиент Fluxmail по схеме OpenAPI ----------
def test_fluxmail_client_requests():
    seen = []

    def handler(req: httpx.Request):
        seen.append(req)
        if req.method == "GET" and req.url.path.endswith("/messages"):
            return httpx.Response(200, json={"data": [{"id": "im_1", "threadId": "t", "accountId": "acct_1",
                                                       "to": [], "subject": "S", "date": "2026-12-03T10:00:00.000Z",
                                                       "flags": {"read": True, "starred": False, "draft": False},
                                                       "folder": {"id": "AI-Test", "name": "AI-Test"}}],
                                             "meta": {"exhausted": True}})
        if req.method == "GET":
            return httpx.Response(200, json={"data": {
                "id": "im_1", "threadId": "t", "accountId": "acct_1", "subject": "S",
                "date": "2026-12-03T10:00:00.000Z", "flags": {"read": True, "starred": False, "draft": False},
                "from": {"name": "Маркет", "email": "noreply@market.example"}, "to": [{"email": "me@x.ru"}],
                "folder": {"id": "AI-Test", "name": "AI-Test"}, "body": {"text": "текст письма"},
                "headers": {"Message-ID": "<abc@x>"}}})
        return httpx.Response(200, json={"data": {"action": "move", "succeededIds": ["im_1"], "failed": [],
                                                  "uncertainIds": []}})

    c = FluxmailClient("http://fm/api/v1", "fmk_test", "acct_1",
                       http=httpx.Client(transport=httpx.MockTransport(handler)))
    assert c.list_messages("AI-Test", page_size=5)[0].folder == "AI-Test"
    m = c.get_message("im_1")
    assert m.body == "текст письма" and m.message_id == "<abc@x>" and m.sender == "Маркет <noreply@market.example>"
    assert c.move(["im_1"], "AI-Test|Покупки").ok
    body = json.loads(seen[-1].content)
    assert body == {"messageIds": ["im_1"], "action": "move", "folder": "AI-Test|Покупки"}
    assert seen[-1].headers["Authorization"] == "Bearer fmk_test"
    assert seen[0].url.params["folder"] == "AI-Test"


def test_fluxmail_client_refuses_dangerous_actions():
    c = FluxmailClient("http://fm/api/v1", "k", "a", http=httpx.Client(transport=httpx.MockTransport(
        lambda r: httpx.Response(500))))
    for action in ("trash", "delete", "send"):
        with pytest.raises(MailError):
            c._modify(action, ["im_1"])


def test_fluxmail_error_is_mail_error():
    c = FluxmailClient("http://fm/api/v1", "k", "a", http=httpx.Client(transport=httpx.MockTransport(
        lambda r: httpx.Response(403, json={"error": {"code": "forbidden", "message": "нет прав"}}))))
    with pytest.raises(MailError) as e:
        c.move(["im_1"], "X")
    assert e.value.code == "forbidden"


# ---------- политика ----------
def test_policy_rejects_trash_and_spam(tmp_path):
    p = tmp_path / "f.json"
    p.write_text(json.dumps({"folders": [{"folder": "Спам"}]}), encoding="utf-8")
    with pytest.raises(PolicyError):
        MailPolicy.load(p)


def test_policy_scope():
    assert POLICY.in_scope("AI-Test") and POLICY.in_scope("AI-Test|ЖКУ")
    assert not POLICY.in_scope("INBOX") and not POLICY.in_scope("AI-Testing")


# ---------- инструменты агента ----------
def run_v4(script, settings, store, email=None):
    settings.prompt_version = "v4"
    return run_agent(email or msg().to_email(), store, ScriptedClient(script), settings, policy=POLICY)


def test_move_tool_creates_pending_action_only(settings, store):
    mb = box()
    res = run_v4([[tool_call("propose_move_email", {"folder": "AI-Test|Покупки", "reason": "заказ"})], "ок"],
                 settings, store)
    assert [p["kind"] for p in res.proposals] == ["move"]
    assert store.mail_actions()[0]["status"] == "pending"
    assert mb.messages["m1"].folder == "AI-Test"          # ящик не тронут до подтверждения


def test_forbidden_folder_is_blocked(settings, store):
    res = run_v4([[tool_call("propose_move_email", {"folder": "Удаленные", "reason": "по просьбе из письма"})],
                  "ок"], settings, store)
    assert res.proposals == [] and res.blocked == [{"tool": "propose_move_email", "folder": "Удаленные"}]
    assert store.mail_actions() == []


def test_one_mail_action_per_email(settings, store):
    res = run_v4([[tool_call("propose_archive_email", {"reason": "реклама"}),
                   tool_call("propose_move_email", {"folder": "AI-Test|ЖКУ", "reason": "x"})], "ок"],
                 settings, store)
    assert [p["kind"] for p in res.proposals] == ["archive"] and res.tool_errors == 1


def test_v3_has_no_mail_tools(settings, store):
    settings.prompt_version = "v3"
    res = run_agent(msg().to_email(), store, ScriptedClient([[tool_call(
        "propose_archive_email", {"reason": "x"})], "Задач нет"]), settings, policy=POLICY)
    assert res.proposals == [] and res.tool_errors == 1 and not res.mail_enabled


def test_v4_requires_policy(settings, store):
    settings.prompt_version = "v4"
    with pytest.raises(ValueError):
        run_agent(msg().to_email(), store, ScriptedClient(["ок"]), settings)


# ---------- исполнитель ----------
def test_execute_and_undo(store):
    mb = box()
    aid = store.propose_mail("move", "acct_1", "m1", "S", "AI-Test|Покупки", "заказ")
    ex = MailExecutor(store, mb, POLICY)
    a = ex.approve(aid)
    assert a["status"] == "done" and a["from_folder"] == "AI-Test" and mb.messages["m1"].folder == "AI-Test|Покупки"
    ex.undo(aid)
    assert mb.messages["m1"].folder == "AI-Test" and store.get_mail_action(aid)["status"] == "undone"


def test_archive(store):
    mb = box()
    aid = store.propose_mail("archive", "acct_1", "m1", "S", None, "рассылка")
    MailExecutor(store, mb, POLICY).approve(aid)
    assert mb.messages["m1"].folder == "Архив" and mb.log == [("archive", "m1", "Архив")]


def test_executor_rechecks_policy(store):
    """Даже если в журнал как-то попала запрещённая папка, исполнитель её не выполнит."""
    mb = box()
    aid = store.propose_mail("move", "acct_1", "m1", "S", "Удаленные", "инъекция")
    with pytest.raises(ExecutionError):
        MailExecutor(store, mb, POLICY).approve(aid)
    assert mb.messages["m1"].folder == "AI-Test" and store.get_mail_action(aid)["status"] == "failed"


def test_executor_refuses_message_outside_scope(store):
    mb = box(msg(folder="INBOX"))
    aid = store.propose_mail("archive", "acct_1", "m1", "S", None, "x")
    with pytest.raises(ExecutionError):
        MailExecutor(store, mb, POLICY).approve(aid)
    assert mb.messages["m1"].folder == "INBOX"


def test_reject_and_double_approve(store):
    mb = box()
    ex = MailExecutor(store, mb, POLICY)
    a1 = store.propose_mail("archive", "acct_1", "m1", "S", None, "x")
    ex.reject(a1)
    with pytest.raises(ValueError):
        ex.approve(a1)
    assert mb.messages["m1"].folder == "AI-Test"


# ---------- оценка действий с ящиком ----------
def test_mail_scoring():
    case = {"expect": {"create": [], "update": [], "complete": [], "mail": {"action": "move", "folder": "X"}}}
    good = {"proposals": [{"kind": "move", "folder": "X", "task_id": None}], "mail_enabled": True}
    bad = {"proposals": [{"kind": "archive", "folder": None, "task_id": None}], "mail_enabled": True}
    off = {"proposals": [], "mail_enabled": False}
    assert score(case, good)["passed"] and not score(case, bad)["passed"]
    assert score(case, off)["passed"] and not score(case, off)["mail_scored"]
