"""Telegram-бот на поддельном Telegram: доступ, разбор почты, кнопки, исправление папки, отмена."""
import copy
from datetime import datetime

import httpx

from app.bot.bot import MailBot
from app.bot.telegram import TelegramAPI, clip
from app.llm import ScriptedClient, tool_call
from app.mail.executor import MailExecutor
from app.service import TaskService

from .test_mail import POLICY, box, msg

ME, STRANGER = 111, 999


class FakeTelegram:
    def __init__(self):
        self.sent, self.edits, self.answers = [], [], []

    def send(self, chat, text, markup=None):
        m = {"message_id": len(self.sent) + 1, "chat": {"id": chat}, "text": text, "reply_markup": markup}
        self.sent.append(m)
        return m

    def edit(self, chat, mid, text, markup=None):
        self.edits.append({"message_id": mid, "text": text, "reply_markup": markup})
        for m in self.sent:
            if m["message_id"] == mid:
                m.update(text=text, reply_markup=markup)

    def answer(self, cid, text=None):
        self.answers.append(text)

    def set_commands(self, commands):
        pass


def make_bot(settings, store, script, *messages):
    settings.prompt_version = "v4"
    mb = box(*messages) if messages else box()
    service = TaskService(settings, ScriptedClient(copy.deepcopy(script)), store, policy=POLICY)
    api = FakeTelegram()
    bot = MailBot(api, service, mb, MailExecutor(store, mb, POLICY), POLICY, allowed_user_id=ME,
                  now=lambda: datetime(2026, 12, 3, 9, 0))
    return bot, api, mb


def text_msg(user, text):
    return {"update_id": 1, "message": {"from": {"id": user}, "chat": {"id": user}, "text": text}}


def press(bot, api, data, user=ME):
    m = next(m for m in reversed(api.sent) if m["reply_markup"] and any(
        b["callback_data"] == data for r in m["reply_markup"]["inline_keyboard"] for b in r))
    bot.handle_update({"update_id": 2, "callback_query": {"id": "cq", "from": {"id": user}, "data": data,
                                                          "message": copy.deepcopy(m)}})
    return m


def buttons(m):
    return [b["callback_data"] for r in (m["reply_markup"] or {}).get("inline_keyboard", []) for b in r]


MOVE = [[tool_call("propose_move_email", {"folder": "AI-Test|Покупки", "reason": "заказ"})], "Задач нет."]


def test_stranger_is_ignored(settings, store):
    bot, api, _ = make_bot(settings, store, MOVE)
    bot.handle_update(text_msg(STRANGER, "/triage"))
    bot.handle_update(text_msg(STRANGER, "/tasks"))
    assert api.sent == []


def test_stranger_cannot_press_buttons(settings, store):
    bot, api, mb = make_bot(settings, store, MOVE)
    bot.handle_update(text_msg(ME, "/triage"))
    card = api.sent[-1]
    data = next(d for d in buttons(card) if d.startswith("m:ok"))
    press(bot, api, data, user=STRANGER)
    assert mb.messages["m1"].folder == "AI-Test" and api.answers == []


def test_triage_card_and_accept(settings, store):
    bot, api, mb = make_bot(settings, store, MOVE)
    bot.handle_update(text_msg(ME, "/triage"))
    card = api.sent[-1]
    assert "📩" in card["text"] and "Покупки" in card["text"]
    assert mb.messages["m1"].folder == "AI-Test"                      # до нажатия ничего не меняется
    press(bot, api, next(d for d in buttons(card) if d.startswith("m:ok")))
    assert mb.messages["m1"].folder == "AI-Test|Покупки"
    assert store.triage_rows()[0]["decision"] == "agree"
    assert any(d.startswith("u:") for d in buttons(card))            # появилась кнопка отмены
    # повторный разбор не берёт то же письмо
    bot.handle_update(text_msg(ME, "/triage"))
    assert "новых писем нет" in api.sent[-1]["text"]


def test_reject_then_correct_folder(settings, store):
    bot, api, mb = make_bot(settings, store, MOVE)
    bot.handle_update(text_msg(ME, "/triage"))
    card = api.sent[-1]
    press(bot, api, next(d for d in buttons(card) if d.startswith("m:no")))
    assert any(d.startswith("f:") for d in buttons(card))            # показаны папки
    key = str(list(POLICY.folders).index("AI-Test|ЖКУ") + 1)
    log_id = store.triage_rows()[0]["id"]
    press(bot, api, f"f:{log_id}:{key}")
    row = store.triage_rows()[0]
    assert row["decision"] == "correct" and row["human_folder"] == "AI-Test|ЖКУ"
    assert mb.messages["m1"].folder == "AI-Test|ЖКУ"


def test_undo_from_card(settings, store):
    bot, api, mb = make_bot(settings, store, MOVE)
    bot.handle_update(text_msg(ME, "/triage"))
    card = api.sent[-1]
    press(bot, api, next(d for d in buttons(card) if d.startswith("m:ok")))
    press(bot, api, next(d for d in buttons(card) if d.startswith("u:")))
    assert mb.messages["m1"].folder == "AI-Test" and store.triage_rows()[0]["decision"] == "undone"


def test_double_press_is_harmless(settings, store):
    bot, api, mb = make_bot(settings, store, MOVE)
    bot.handle_update(text_msg(ME, "/triage"))
    card = copy.deepcopy(api.sent[-1])
    data = next(d for d in buttons(card) if d.startswith("m:ok"))
    for _ in range(2):
        bot.handle_update({"update_id": 3, "callback_query": {"id": "cq", "from": {"id": ME}, "data": data,
                                                              "message": copy.deepcopy(card)}})
    assert [a["status"] for a in store.mail_actions(status=None)] == ["done"]
    assert "Уже обработано" in api.answers[-1]


def test_keep_in_place_and_task_buttons(settings, store):
    script = [[tool_call("propose_create_task", {"title": "Забрать заказ",
                                                 "source_quote": "Ваш заказ доставлен"})], "Предложена задача."]
    bot, api, mb = make_bot(settings, store, script)
    bot.handle_update(text_msg(ME, "/triage"))
    card = api.sent[-1]
    task_btn = next(d for d in buttons(card) if d.startswith("t:ok"))
    press(bot, api, task_btn)
    assert len(store.list_tasks()) == 2                                # задача сохранена (+1 из фикстуры)
    log_id = store.triage_rows()[0]["id"]
    press(bot, api, f"l:ok:{log_id}")
    assert store.triage_rows()[0]["decision"] == "agree" and buttons(card) == []


def test_plan_and_done(settings, store):
    bot, api, _ = make_bot(settings, store, [])
    bot.handle_update(text_msg(ME, "/week"))
    assert "Подготовить отчёт по бурению" in api.sent[-1]["text"]
    bot.handle_update(text_msg(ME, "/done 1"))
    assert store.get_task(1)["status"] == "done"


def test_digest_once_per_day(settings, store):
    bot, api, _ = make_bot(settings, store, [])
    bot.digest_time = "08:00"
    bot.tick()
    bot.tick()
    assert sum("Доброе утро" in m["text"] for m in api.sent) == 1


def test_telegram_api_hides_token_in_errors():
    api = TelegramAPI("123:SECRET", http=httpx.Client(transport=httpx.MockTransport(
        lambda r: (_ for _ in ()).throw(httpx.ConnectError("boom")))))
    try:
        api.send(1, "x")
    except Exception as e:  # noqa: BLE001
        assert "SECRET" not in str(e)
    assert len(clip("я" * 5000)) <= 4000


def test_stats_shows_spend(settings, store, tmp_path):
    import json as _json
    log = tmp_path / "requests.jsonl"
    log.write_text("\n".join(_json.dumps(r) for r in [
        {"ts": "2026-12-03T08:00:00", "event": "process", "tokens": 6000, "cost_usd": 0.0007},
        {"ts": "2026-11-20T08:00:00", "event": "process", "tokens": 6000, "cost_usd": 0.0009},
        {"ts": "2026-12-03T08:01:00", "event": "approve"},
    ]), encoding="utf-8")
    settings.log_path = str(log)
    bot, api, _ = make_bot(settings, store, [])
    bot.handle_update(text_msg(ME, "/stats"))
    text = api.sent[-1]["text"]
    assert "Сегодня: $0.001 — 1 писем" in text and "За 30 дней: $0.002 — 2 писем" in text
