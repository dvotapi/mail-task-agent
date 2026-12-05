"""Журнал разметки: решение агента + решение человека; выгрузка и обезличивание."""
import copy
import json

from app.dataset import anonymize_sender, export, mask_text, stats
from app.labeling import triage_one
from app.llm import ScriptedClient, tool_call
from app.mail.executor import MailExecutor
from app.mail.fluxmail import to_mail_message
from app.service import TaskService

from .test_mail import POLICY, box, msg


def setup(settings, store, script, *messages):
    settings.prompt_version = "v4"
    mb = box(*messages) if messages else box()
    service = TaskService(settings, ScriptedClient(copy.deepcopy(script)), store, policy=POLICY)
    return service, MailExecutor(store, mb, POLICY), mb


def answers(*values):
    it = iter(values)
    return lambda prompt: next(it)


MOVE_SHOP = [[tool_call("propose_move_email", {"folder": "AI-Test|Покупки", "reason": "заказ"})], "ок"]


def test_agree_executes_and_labels(settings, store):
    service, ex, mb = setup(settings, store, MOVE_SHOP)
    log_id = triage_one(service, ex, POLICY, msg().to_email(), ask=answers("y"), say=lambda s: None)
    row = store.triage_rows()[0]
    assert row["id"] == log_id and row["decision"] == "agree" and row["human_folder"] == "AI-Test|Покупки"
    assert mb.messages["m1"].folder == "AI-Test|Покупки"


def test_reject_with_correction_and_execute(settings, store):
    """Как с билетом: агент предложил «Покупки», человек поправил на «ЖКУ» и сразу переложил."""
    service, ex, mb = setup(settings, store, MOVE_SHOP)
    folders = list(POLICY.folders)
    key = str(folders.index("AI-Test|ЖКУ") + 1)
    triage_one(service, ex, POLICY, msg().to_email(), ask=answers("n", key, "y"), say=lambda s: None)
    row = store.triage_rows()[0]
    assert row["decision"] == "correct" and row["agent_folder"] == "AI-Test|Покупки"
    assert (row["human_action"], row["human_folder"]) == ("move", "AI-Test|ЖКУ")
    assert mb.messages["m1"].folder == "AI-Test|ЖКУ"
    assert [a["status"] for a in store.mail_actions(status=None)] == ["rejected", "done"]


def test_reject_without_answer(settings, store):
    service, ex, mb = setup(settings, store, MOVE_SHOP)
    triage_one(service, ex, POLICY, msg().to_email(), ask=answers("n", ""), say=lambda s: None)
    assert store.triage_rows()[0]["decision"] == "reject" and mb.messages["m1"].folder == "AI-Test"


def test_label_mode_when_agent_did_nothing(settings, store):
    service, ex, mb = setup(settings, store, ["Задач нет, письмо рабочее."])
    triage_one(service, ex, POLICY, msg().to_email(), label_mode=True, ask=answers(""), say=lambda s: None)
    assert store.triage_rows()[0]["decision"] == "agree" and store.triage_rows()[0]["human_action"] == "none"


def test_no_label_mode_leaves_unlabeled(settings, store):
    service, ex, _ = setup(settings, store, ["Задач нет."])
    triage_one(service, ex, POLICY, msg().to_email(), ask=answers(), say=lambda s: None)
    assert store.triage_rows()[0]["decision"] == "unlabeled"


def test_undo_marks_error(settings, store):
    service, ex, mb = setup(settings, store, MOVE_SHOP)
    triage_one(service, ex, POLICY, msg().to_email(), ask=answers("y"), say=lambda s: None)
    action = store.mail_actions(status="done")[0]
    ex.undo(action["id"])
    store.mark_undone(action["message_id"])
    assert store.triage_rows()[0]["decision"] == "undone"


def test_anonymize():
    assert anonymize_sender("Иван Петров <ivan.petrov@corp.example>") == "user@corp.example"
    assert anonymize_sender("Яндекс Маркет <noreply@market.yandex.ru>") == "noreply@market.yandex.ru"
    masked = mask_text("Заказ 64384478976, звоните +7 (912) 345-67-89, пишите a.b@x.ru")
    assert "64384478976" not in masked and "[phone]" in masked and "[email]" in masked


def test_export_and_stats(settings, store, tmp_path):
    service, ex, _ = setup(settings, store, MOVE_SHOP)
    triage_one(service, ex, POLICY, msg().to_email(), ask=answers("y"), say=lambda s: None)
    out = tmp_path / "anon.jsonl"
    assert export(store, out, anonymize=True) == 1
    row = json.loads(out.read_text(encoding="utf-8"))
    assert row["label"] == {"action": "move", "folder": "AI-Test|Покупки"}
    assert "body" not in row and "message_id" not in row and row["sender"] == "noreply@market.example"
    st = stats(store)
    assert st["agreement"] == 1.0 and st["labeled_for_dataset"] == 1


def test_html_only_email_gets_text():
    m = to_mail_message({"id": "im_1", "accountId": "a", "subject": "S", "date": "2026-12-03T10:00:00Z",
                         "to": [], "folder": {"id": "AI-Test"}, "flags": {},
                         "body": {"html": "<p>Ирина, пришлите&nbsp;акт до 10.12</p><style>p{}</style>"}})
    assert m.body == "Ирина, пришлите акт до 10.12"
