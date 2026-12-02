"""План на день / неделю / месяц — кодом из сохранённых задач (проверяемо в eval)."""
from __future__ import annotations

from datetime import date

from .db import TaskStore, period_bounds


def build_plan(store: TaskStore, period: str, today: date) -> dict:
    start, end = period_bounds(period, today)
    open_tasks = store.list_tasks(status="open")
    overdue = [t for t in open_tasks if t["due_date"] and t["due_date"] < today.isoformat()]
    in_period = [t for t in open_tasks if t["due_date"] and start.isoformat() <= t["due_date"] <= end.isoformat()
                 and t["due_date"] >= today.isoformat()]
    undated = [t for t in open_tasks if not t["due_date"]]
    days: dict[str, list[dict]] = {}
    for t in in_period:
        days.setdefault(t["due_date"], []).append(t)
    return {"period": period, "from": start.isoformat(), "to": end.isoformat(), "today": today.isoformat(),
            "overdue": overdue, "days": days, "undated": undated}


def render_plan(plan: dict) -> str:
    names = {"day": "день", "week": "неделю", "month": "месяц"}
    lines = [f"План на {names[plan['period']]}: {plan['from']} — {plan['to']}"]
    if plan["overdue"]:
        lines.append("\nПросрочено:")
        lines += [f"  ! {t['due_date']}  {t['title']}  (#{t['id']})" for t in plan["overdue"]]
    for day, tasks in sorted(plan["days"].items()):
        lines.append(f"\n{day}:")
        lines += [f"  • {t['title']}  (#{t['id']})" for t in tasks]
    if plan["undated"]:
        lines.append("\nБез срока:")
        lines += [f"  • {t['title']}  (#{t['id']})" for t in plan["undated"]]
    if len(lines) == 1:
        lines.append("Задач нет.")
    return "\n".join(lines)
