import sys
from datetime import datetime
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.config import Settings  # noqa: E402
from app.db import TaskStore  # noqa: E402
from app.models import Email  # noqa: E402


@pytest.fixture
def settings(tmp_path):
    s = Settings()
    s.user_name, s.user_emails = "Ирина", ["irina@example.com"]
    s.db_path = ":memory:"
    s.log_path = str(tmp_path / "requests.jsonl")
    s.trace_dir = ""
    return s


@pytest.fixture
def store():
    st = TaskStore(":memory:")
    st.seed([{"id": 1, "title": "Подготовить отчёт по бурению", "due_date": "2026-12-04"}])
    return st


@pytest.fixture
def email():
    return Email.model_validate({
        "id": "m1", "date": "2026-12-02T10:00:00", "from": "boss@example.com", "to": ["irina@example.com"],
        "subject": "Отчёт",
        "body": "Ирина, отчёт по бурению перенесём: пришлите до 10 декабря. "
                "И подготовьте смету на взрывные работы до пятницы.",
    })


def make_email(body: str, when: str = "2026-12-02T10:00:00") -> Email:
    return Email.model_validate({"id": "x", "date": when, "from": "a@b.c", "to": ["irina@example.com"], "body": body})


@pytest.fixture
def now():
    return datetime(2026, 12, 2, 10)
