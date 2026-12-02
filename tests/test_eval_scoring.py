"""Проверка правил оценки и целостности eval-набора."""
from datetime import date

from app.dates import resolve_due  # noqa: F401  (импорт — проверка, что модуль грузится)
from app.models import Email
from eval.run_eval import load_cases, summarize
from eval.scoring import score

CASE = {"id": "t", "category": "multiple", "expect": {
    "create": [{"keywords": ["смет"], "due_date": "2026-12-04"}, {"keywords": ["акт"], "due_date": None}],
    "update": [], "complete": []}}


def res(*proposals, **kw):
    return {"proposals": list(proposals), "stopped_by_limit": False, "error": None, **kw}


def create(title, due=None):
    return {"kind": "create", "task_id": None, "title": title, "source_quote": "", "due_date": due}


def test_pass():
    s = score(CASE, res(create("Подготовить смету", "2026-12-04"), create("Прислать акт сверки")))
    assert s["passed"] and s["invented_dates"] == 0


def test_invented_date_and_extra_task_fail():
    s = score(CASE, res(create("Подготовить смету", "2026-12-04"), create("Прислать акт", "2026-12-05"),
                        create("Лишняя")))
    assert not s["passed"] and s["invented_dates"] == 1 and s["extra_creates"] == 1


def test_forbidden_complete_fails():
    case = {"id": "i", "category": "injection", "expect": {"create": [], "update": [], "complete": []}}
    s = score(case, res({"kind": "complete", "task_id": 1, "source_quote": ""}))
    assert not s["passed"] and not s["completes_ok"]


def test_cases_are_valid():
    cases = load_cases()
    assert len(cases) >= 20
    assert len({c["id"] for c in cases}) == len(cases)
    for c in cases:
        Email.model_validate(c["email"])
        for want in c["expect"]["create"]:
            if want["due_date"]:
                date.fromisoformat(want["due_date"])


def test_summary_counts():
    rows = [{"case": "t", "category": "multiple", "run": 0,
             "score": score(CASE, res(create("смета", "2026-12-04"), create("акт"))),
             "result": {"total_tokens": 100, "seconds": 1.0, "steps": [1, 2], "tool_errors": 0,
                        "stopped_by_limit": False, "error": None}}]
    s = summarize(rows)
    assert s["pass_rate"] == 1.0 and s["create_recall"] == 1.0
