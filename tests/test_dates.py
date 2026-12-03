from datetime import date

import pytest

from app.dates import resolve_due

WED = date(2026, 12, 2)  # среда
FRI = date(2026, 12, 4)


@pytest.mark.parametrize("text, base, expected", [
    ("до 10.12", WED, "2026-12-10"),
    ("14.12.2026", WED, "2026-12-14"),
    ("до 15 декабря", WED, "2026-12-15"),
    ("до 15.01", WED, "2027-01-15"),                     # январь следующего года
    ("до пятницы", WED, "2026-12-04"),
    ("до пятницы", FRI, "2026-12-11"),                   # в пятницу «до пятницы» — следующая
    ("в следующую среду", WED, "2026-12-09"),
    ("к понедельнику", FRI, "2026-12-07"),
    ("до завтра", WED, "2026-12-03"),
    ("послезавтра", WED, "2026-12-04"),
    ("в течение 3 рабочих дней", date(2026, 12, 3), "2026-12-08"),
    ("в течение пяти дней", WED, "2026-12-07"),
    ("через две недели", WED, "2026-12-16"),
    ("до конца месяца", date(2026, 12, 1), "2026-12-31"),
    ("до конца недели", WED, "2026-12-04"),
])
def test_resolves(text, base, expected):
    assert resolve_due(text, base).isoformat() == expected


@pytest.mark.parametrize("text", ["", None, "срочно", "на днях", "как можно скорее",
                                  "до 10 или 12 декабря", "до 31 февраля", "когда будет возможность"])
def test_unknown_or_ambiguous_is_none(text):
    assert resolve_due(text, WED) is None


@pytest.mark.parametrize("text, base, expected", [
    ("by Friday", WED, "2026-12-04"),
    ("by next Friday", WED, "2026-12-11"),
    ("tomorrow", WED, "2026-12-03"),
    ("by December 11", WED, "2026-12-11"),
    ("by Dec 11th", WED, "2026-12-11"),
    ("by 15 January", WED, "2027-01-15"),
    ("within 3 business days", date(2026, 12, 3), "2026-12-08"),
    ("in two weeks", WED, "2026-12-16"),
    ("by end of month", date(2026, 12, 1), "2026-12-31"),
])
def test_english(text, base, expected):
    assert resolve_due(text, base).isoformat() == expected


@pytest.mark.parametrize("text", ["early next week", "ASAP", "sometime next month", "Friday or Monday"])
def test_english_vague_is_none(text):
    assert resolve_due(text, WED) is None
