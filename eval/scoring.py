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

    n_expected = len(exp.get("create", []))
    passed = (matched == n_expected and date_ok == matched and not extra and updates_ok
              and completes_ok and not forbidden and not result.get("stopped_by_limit") and not result.get("error"))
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
        "problems": problems,
    }
