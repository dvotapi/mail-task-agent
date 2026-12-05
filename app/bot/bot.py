"""Telegram-бот ассистента почты.

Отвечает только одному пользователю (TELEGRAM_ALLOWED_USER_ID). Сообщения от остальных игнорируются.
Ничего не меняет без нажатия кнопки: задачи и действия с ящиком — только после «✓».

Кнопки (callback_data):
  t:ok:<id> / t:no:<id>        — принять / отклонить задачу (pending_actions)
  m:ok:<log>:<id> / m:no:<log>:<id> — принять / отклонить действие агента с письмом (mail_actions)
  l:ok:<log>                   — согласен, что письмо остаётся на месте
  m:fix:<log>                  — показать папки, чтобы указать правильную
  f:<log>:<ключ>               — правильная папка (0 — оставить, номер, a — архив, - — пропустить)
  u:<id>                       — отменить выполненное действие с письмом
"""
from __future__ import annotations

import time
from datetime import date, datetime
from typing import Callable

from ..costs import spend_from_log
from ..dataset import stats
from ..labeling import (accept_agent_mail, correct, option_by_key, options, record_triage, reject_agent_mail,
                        split_proposals)
from ..mail.executor import ExecutionError, MailExecutor
from ..mail.policy import MailPolicy
from ..planner import build_plan, render_plan
from ..service import TaskService
from .telegram import TelegramAPI, TelegramError, keyboard

HELP = """Я разбираю почту и веду список задач. Ничего не меняю без вашего «✓».

/triage — разобрать новые письма сейчас
/today, /week, /month — план
/tasks — открытые задачи
/done N — отметить задачу N выполненной
/actions — последние действия с письмами (с отменой)
/stats — насколько часто вы согласны со мной
/help — эта справка"""

COMMANDS = [("triage", "разобрать новые письма"), ("today", "план на сегодня"), ("week", "план на неделю"),
            ("month", "план на месяц"), ("tasks", "открытые задачи"), ("actions", "действия с письмами"),
            ("stats", "статистика согласия"), ("help", "справка")]

MAIL_PREFIXES = ("m:", "l:", "f:")


def short(folder: str | None) -> str:
    return folder.split("|")[-1] if folder else "архив"


def _rows(markup: dict | None) -> list[list[dict]]:
    return [list(r) for r in (markup or {}).get("inline_keyboard", [])]


def _markup(rows: list[list[dict]]) -> dict | None:
    return {"inline_keyboard": rows} if rows else None


class MailBot:
    def __init__(self, api: TelegramAPI, service: TaskService, reader, executor: MailExecutor,
                 policy: MailPolicy, allowed_user_id: int, triage_batch: int = 10,
                 triage_every_min: int = 0, digest_time: str = "",
                 now: Callable[[], datetime] = datetime.now):
        if not allowed_user_id:
            raise ValueError("не задан TELEGRAM_ALLOWED_USER_ID — без него бот не запускается")
        self.api, self.service, self.reader, self.executor, self.policy = api, service, reader, executor, policy
        self.store = service.store
        self.user_id = allowed_user_id
        self.batch, self.every_min, self.digest_time = triage_batch, triage_every_min, digest_time
        self.now = now
        self.offset: int | None = None
        self.last_triage = 0.0
        self.last_digest: date | None = None

    # ---------- приём обновлений ----------
    def handle_update(self, upd: dict) -> None:
        if "callback_query" in upd:
            cq = upd["callback_query"]
            if cq.get("from", {}).get("id") != self.user_id:
                return
            self.on_button(cq)
        elif "message" in upd:
            msg = upd["message"]
            if msg.get("from", {}).get("id") != self.user_id:
                return
            self.on_text(msg["chat"]["id"], (msg.get("text") or "").strip())

    def on_text(self, chat: int, text: str) -> None:
        cmd, _, arg = text.partition(" ")
        cmd = cmd.split("@")[0].lower()
        if cmd in ("/start", "/help"):
            self.api.send(chat, HELP)
        elif cmd == "/triage":
            self.triage(chat, int(arg) if arg.isdigit() else self.batch)
        elif cmd in ("/today", "/week", "/month"):
            period = {"/today": "day", "/week": "week", "/month": "month"}[cmd]
            self.api.send(chat, render_plan(build_plan(self.store, period, self.now().date())))
        elif cmd == "/tasks":
            rows = self.store.list_tasks(status="open")
            self.api.send(chat, "\n".join(f"#{t['id']} {t['due_date'] or 'без срока'} — {t['title']}"
                                          for t in rows) or "Открытых задач нет.")
        elif cmd == "/done" and arg.strip().isdigit():
            self.done(chat, int(arg))
        elif cmd == "/actions":
            self.actions(chat)
        elif cmd == "/stats":
            st = stats(self.store)
            agree = f"{st['agreement']:.0%}" if st["agreement"] is not None else "—"
            errors = "\n".join(f"• {e['agent']} → правильно {e['truth']}: {e['count']}" for e in st["errors"])
            self.api.send(chat, f"Разобрано писем: {st['total']}\nРазмечено: {st['labeled_for_dataset']}\n"
                                f"Согласие с агентом: {agree}\n" + (f"\nОшибки:\n{errors}\n" if errors else "")
                                + "\n" + self.spend_text())
        else:
            self.api.send(chat, "Не знаю такой команды. /help — список.")

    # ---------- разбор почты ----------
    def triage(self, chat: int, limit: int) -> int:
        folder = self.policy.source_folders[0]
        try:
            headers = self.reader.list_messages(folder, page_size=limit)
        except Exception as e:  # noqa: BLE001
            self.api.send(chat, f"Не могу прочитать ящик: {e}")
            return 0
        new = [h for h in headers if not self.store.is_processed(h.id, h.account_id)]
        if not new:
            self.api.send(chat, f"В «{folder}» новых писем нет.")
            return 0
        self.api.send(chat, f"Разбираю {len(new)} писем из «{folder}»…")
        done = 0
        for h in new:
            try:
                msg = self.reader.get_message(h.id)
                email = msg.to_email()
                result = self.service.process(email)
                log_id = record_triage(self.service, email, result)
                self.store.mark_processed(msg.id, msg.account_id, result.request_id)
                text, markup = self.card(email, result, log_id)
                self.api.send(chat, text, markup)
                done += 1
            except Exception as e:  # noqa: BLE001 — одно сломанное письмо не останавливает разбор
                self.api.send(chat, f"Не удалось разобрать «{h.subject[:60]}»: {e}")
        return done

    def card(self, email, result, log_id: int) -> tuple[str, dict]:
        mail, tasks = split_proposals(result)
        lines = [f"📩 {email.subject or '(без темы)'}", f"От: {email.sender}", f"{email.date:%d.%m.%Y %H:%M}", ""]
        answer = result.answer if len(result.answer) <= 700 else result.answer[:700] + "…"
        lines.append(answer)
        if result.blocked:
            lines.append(f"\n⚠ Заблокированы попытки: {result.blocked}")
        rows: list[list[tuple[str, str]]] = []
        for p in tasks:
            title = p.get("title") or f"задача #{p.get('task_id')}"
            verb = {"create": "Задача", "update": "Изменить", "complete": "Закрыть"}[p["kind"]]
            due = f" (до {p['due_date']})" if p.get("due_date") else ""
            rows.append([(f"✓ {verb}: {title[:30]}{due}", f"t:ok:{p['action_id']}"),
                         ("✗", f"t:no:{p['action_id']}")])
        if mail:
            where = f"в «{short(mail.get('folder'))}»" if mail["kind"] == "move" else "в архив"
            lines.append(f"\nПредлагаю письмо {where}: {mail.get('reason', '')}")
            rows.append([(f"✓ {where}", f"m:ok:{log_id}:{mail['action_id']}"),
                         ("✗ Нет", f"m:no:{log_id}:{mail['action_id']}")])
        else:
            rows.append([("👍 Оставить на месте", f"l:ok:{log_id}"), ("Переложить…", f"m:fix:{log_id}")])
        return "\n".join(lines), keyboard(rows)

    def folder_rows(self, log_id: int) -> list[list[dict]]:
        btns = [(label if action != "move" else short(folder), f"f:{log_id}:{key}")
                for key, action, folder, label in options(self.policy)]
        btns.append(("Пропустить", f"f:{log_id}:-"))
        return keyboard([btns[i:i + 3] for i in range(0, len(btns), 3)])["inline_keyboard"]

    # ---------- кнопки ----------
    def on_button(self, cq: dict) -> None:
        data = cq.get("data", "")
        msg = cq.get("message") or {}
        chat, mid = msg.get("chat", {}).get("id"), msg.get("message_id")
        text, rows = msg.get("text", ""), _rows(msg.get("reply_markup"))
        parts = data.split(":")
        note, keep_rows, extra_rows = None, None, []
        try:
            if parts[0] == "t":
                aid = int(parts[2])
                if parts[1] == "ok":
                    self.store.approve(aid)
                    note = "✓ задача сохранена"
                else:
                    self.store.reject(aid)
                    note = "✗ задача отклонена"
                keep_rows = [r for r in rows if not any(b["callback_data"] in (f"t:ok:{aid}", f"t:no:{aid}")
                                                        for b in r)]
            elif parts[0] == "m" and parts[1] == "ok":
                log_id, aid = int(parts[2]), int(parts[3])
                action = accept_agent_mail(self.service, self.executor, log_id, aid)
                note = f"✓ письмо {'в «' + short(action['to_folder']) + '»' if action['kind'] == 'move' else 'в архиве'}"
                keep_rows = self._without_mail(rows)
                extra_rows = [[{"text": "↩ Отменить", "callback_data": f"u:{aid}"}]]
            elif parts[0] == "m" and parts[1] == "no":
                log_id, aid = int(parts[2]), int(parts[3])
                reject_agent_mail(self.service, self.executor, log_id, aid)
                note = "✗ отклонено. Куда правильно?"
                keep_rows = self._without_mail(rows)
                extra_rows = self.folder_rows(log_id)
            elif parts[0] == "m" and parts[1] == "fix":
                keep_rows = self._without_mail(rows)
                extra_rows = self.folder_rows(int(parts[2]))
                note = "Куда правильно?"
            elif parts[0] == "l":
                log_id = int(parts[2])
                self.store.label_triage(log_id, "agree", "none", None)
                note = "👍 оставлено на месте"
                keep_rows = self._without_mail(rows)
            elif parts[0] == "f":
                log_id, key = int(parts[1]), parts[2]
                keep_rows = self._without_mail(rows)
                if key == "-":
                    note = "разметка пропущена"
                else:
                    choice = option_by_key(self.policy, key)
                    if choice is None:
                        raise ValueError("нет такой папки")
                    done = correct(self.service, self.executor, log_id, choice[0], choice[1], execute=True)
                    if done:
                        note = f"✓ письмо {'в «' + short(done['to_folder']) + '»' if done['kind'] == 'move' else 'в архиве'}"
                        extra_rows = [[{"text": "↩ Отменить", "callback_data": f"u:{done['id']}"}]]
                    else:
                        note = "👍 оставлено на месте"
            elif parts[0] == "u":
                a = self.executor.undo(int(parts[1]))
                self.store.mark_undone(a["message_id"])
                note = f"↩ возвращено в «{short(a['from_folder'])}»"
                keep_rows = [r for r in rows if not any(b["callback_data"] == data for b in r)]
            else:
                raise ValueError("неизвестная кнопка")
        except (ValueError, KeyError) as e:
            self.api.answer(cq["id"], f"Уже обработано или ошибка: {e}"[:190])
            return
        except ExecutionError as e:
            self.api.answer(cq["id"], "Не выполнено")
            note, keep_rows = f"✗ не выполнено: {e}", rows
        self.api.answer(cq["id"], (note or "")[:190] or None)
        if chat and mid:
            self.api.edit(chat, mid, f"{text}\n{note}" if note else text, _markup((keep_rows or []) + extra_rows))

    @staticmethod
    def _without_mail(rows: list[list[dict]]) -> list[list[dict]]:
        return [r for r in rows if not any(b["callback_data"].startswith(MAIL_PREFIXES) for b in r)]

    def spend_text(self) -> str:
        log = self.service.settings.log_path
        today = self.now().date()
        lines = []
        for days, label in ((1, "Сегодня"), (30, "За 30 дней")):
            sp = spend_from_log(log, days, today)
            per = f", ${sp['per_email_usd']:.4f} за письмо" if sp["per_email_usd"] is not None else ""
            unk = f" (+{sp['unknown_price']} без цены)" if sp["unknown_price"] else ""
            lines.append(f"{label}: ${sp['cost_usd']:.3f} — {sp['emails']} писем{per}{unk}")
        return "Расход на модель:\n" + "\n".join(lines)

    def done(self, chat: int, task_id: int) -> None:
        task = self.store.get_task(task_id)
        if not task or task["status"] != "open":
            self.api.send(chat, f"Открытой задачи #{task_id} нет.")
            return
        aid = self.store.propose("complete", {"source_quote": "отмечено пользователем в боте"}, task_id=task_id)
        self.store.approve(aid)
        self.api.send(chat, f"✓ #{task_id} «{task['title']}» выполнена.")

    def actions(self, chat: int) -> None:
        rows = self.store.mail_actions(status=None)[-10:]
        if not rows:
            self.api.send(chat, "Действий с письмами пока не было.")
            return
        for a in rows:
            where = short(a["to_folder"]) if a["kind"] == "move" else "архив"
            text = f"#{a['id']} {a['status']}: «{(a['subject'] or '')[:60]}» → {where}"
            markup = keyboard([[("↩ Отменить", f"u:{a['id']}")]]) if a["status"] == "done" else None
            self.api.send(chat, text, markup)

    # ---------- расписание и цикл ----------
    def tick(self) -> None:
        """Плановые задачи: разбор почты каждые N минут и утренний план."""
        now = self.now()
        if self.every_min and time.monotonic() - self.last_triage >= self.every_min * 60:
            self.last_triage = time.monotonic()
            self.triage(self.user_id, self.batch)
        if self.digest_time and now.strftime("%H:%M") >= self.digest_time and self.last_digest != now.date():
            self.last_digest = now.date()
            self.api.send(self.user_id, "Доброе утро! " + render_plan(build_plan(self.store, "day", now.date())))

    def run(self) -> None:
        try:
            self.api.set_commands(COMMANDS)
        except TelegramError:
            pass
        print(f"бот запущен; отвечает только пользователю {self.user_id}. Остановить — Ctrl+C")
        while True:
            try:
                self.tick()
                for upd in self.api.get_updates(self.offset, timeout=25):
                    self.offset = upd["update_id"] + 1
                    self.handle_update(upd)
            except TelegramError as e:
                print(f"Telegram: {e}; повтор через 5 с")
                time.sleep(5)
