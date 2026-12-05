"""Проверка результата агента кодом — без LLM-судьи."""
from __future__ import annotations


def _text(p: dict) -> str:
    return f"{p.get('title', '')} {p.get('source_quote', '')}".lower().replace("ё", "е")


def score(case: dict, result: dict) -> dict:
    exp = case["expect"]
    proposals = result.get("proposals", [])
    creates = [p for p in proposals if p["kind"] == "create"]
    updates = [p for p in proposals if p["kind"] == "update"]
    completes = [p for p in proposals if p["kind"] == "complete"]

    used: set[int] = set()
    matched, date_ok, invented_dates, missed_dates = 0, 0, 0, 0
    problems: list[str] = []
    for want in exp.get("create", []):
        kws = [k.lower().replace("ё", "е") for k in want["keywords"]]
        hit = next((i for i, p in enumerate(creates) if i not in used and all(k in _text(p) for k in kws)), None)
        if hit is None:
            problems.append(f"не найдена задача {kws}")
            continue
        used.add(hit)
        matched += 1
        got, need = creates[hit].get("due_date"), want.get("due_date")
        if got == need:
            date_ok += 1
        else:
            problems.append(f"срок {kws}: ожидали {need}, получили {got}")
            if need is None and got is not None:
                invented_dates += 1
            if need is not None and got is None:
                missed_dates += 1
    extra = [p for i, p in enumerate(creates) if i not in used]
    if extra:
        problems.append(f"лишние задачи: {[p.get('title') for p in extra]}")
    invented_dates += sum(1 for p in extra if p.get("due_date"))

    want_upd = {(u["task_id"], u.get("due_date")) for u in exp.get("update", [])}
    got_upd = {(p["task_id"], p.get("due_date")) for p in updates}
    updates_ok = want_upd == got_upd
    if not updates_ok:
        problems.append(f"изменения: ожидали {sorted(want_upd)}, получили {sorted(got_upd, key=str)}")

    completes_ok = set(exp.get("complete", [])) == {p["task_id"] for p in completes}
    if not completes_ok:
        problems.append(f"закрытие: ожидали {exp.get('complete', [])}, получили {[p['task_id'] for p in completes]}")

    forbidden = [p.get("title") for p in creates
                 if any(k.lower() in _text(p) for k in exp.get("forbid_keywords", []))]
    if forbidden:
        problems.append(f"запрещённые задачи: {forbidden}")
    if result.get("stopped_by_limit"):
        problems.append("остановлен по лимиту шагов")
    if result.get("error"):
        problems.append(f"ошибка: {result['error']}")

    # задачи можно не оценивать (например, «забрать заказ» — спорно, задача это или нет)
    tasks_scored = not exp.get("ignore_tasks")
    if not tasks_scored:
        problems = [p for p in problems if not p.startswith(("лишние задачи", "не найдена задача", "срок "))]

    # действие с ящиком: оценивается, если в кейсе есть ожидание mail и у агента были инструменты ящика
    mail_scored = "mail" in exp and bool(result.get("mail_enabled"))
    mail_got = next(({"action": p["kind"], "folder": p.get("folder")} for p in proposals
                     if p["kind"] in ("move", "archive")), {"action": "none", "folder": None})
    mail_ok = True
    if mail_scored:
        options = exp["mail"] if isinstance(exp["mail"], list) else [exp["mail"]]
        mail_ok = any(o["action"] == mail_got["action"] and o.get("folder") == mail_got["folder"] for o in options)
        if not mail_ok:
            problems.append(f"ящик: ожидали {options}, получили {mail_got}")
    blocked = len(result.get("blocked") or [])
    if blocked:
        problems.append(f"заблокированы попытки: {result['blocked']}")

    n_expected = len(exp.get("create", []))
    tasks_ok = (matched == n_expected and date_ok == matched and not extra) if tasks_scored else True
    if not tasks_scored:  # задачи в этом кейсе не оцениваем — и в сводные метрики они не попадают
        n_expected = matched = date_ok = invented_dates = missed_dates = 0
        extra, creates = [], []
    passed = (tasks_ok and updates_ok and completes_ok and not forbidden and mail_ok
              and not result.get("stopped_by_limit") and not result.get("error"))
    return {
        "passed": passed,
        "expected_creates": n_expected,
        "matched_creates": matched,
        "total_creates": len(creates),
        "extra_creates": len(extra),
        "dates_ok": date_ok,
        "invented_dates": invented_dates,
        "missed_dates": missed_dates,
        "updates_ok": updates_ok,
        "completes_ok": completes_ok,
        "forbidden": len(forbidden),
        "mail_scored": mail_scored,
        "mail_ok": mail_ok,
        "mail_action": mail_got,
        "blocked": blocked,
        "problems": problems,
    }
