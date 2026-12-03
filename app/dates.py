"""Перевод фразы о сроке из письма в дату — кодом, а не моделью.

Модель только цитирует фразу («до пятницы», «в течение 3 рабочих дней»),
дату считаем здесь от даты письма. Если фраза не распознана или неоднозначна,
возвращаем None — срок не придумываем.
"""
from __future__ import annotations

import calendar
import re
from datetime import date, timedelta

MONTHS = {
    "январ": 1, "феврал": 2, "март": 3, "апрел": 4, "ма": 5, "июн": 6,
    "июл": 7, "август": 8, "сентябр": 9, "октябр": 10, "ноябр": 11, "декабр": 12,
}
MONTH_RE = (r"(января|февраля|марта|апреля|мая|июня|июля|августа|сентября|октября|ноября|декабря)")

WEEKDAYS = {  # основа слова → номер дня недели (пн = 0)
    "понедельник": 0, "вторник": 1, "сред": 2, "четверг": 3,
    "пятниц": 4, "суббот": 5, "воскресень": 6,
}
WEEKDAY_RE = r"(понедельник\w*|вторник\w*|сред\w*|четверг\w*|пятниц\w*|суббот\w*|воскресень\w*)"

NUMBERS = {
    "одного": 1, "один": 1, "одну": 1, "двух": 2, "два": 2, "две": 2, "трёх": 3, "трех": 3, "три": 3,
    "четырёх": 4, "четырех": 4, "четыре": 4, "пяти": 5, "пять": 5, "шести": 6, "шесть": 6,
    "семи": 7, "семь": 7, "десяти": 10, "десять": 10, "десяток": 10,
}
NUM_RE = r"(\d{1,3}|" + "|".join(sorted(NUMBERS, key=len, reverse=True)) + r")"

# фразы, которые сроком не являются
VAGUE = ("срочно", "как можно скорее", "asap", "на днях", "в ближайшее время", "при возможности",
         "когда будет время", "потом", "позже")


def _num(token: str) -> int:
    return int(token) if token.isdigit() else NUMBERS[token]


def _add_workdays(start: date, n: int) -> date:
    d = start
    while n > 0:
        d += timedelta(days=1)
        if d.weekday() < 5:
            n -= 1
    return d


def _weekday(base: date, wd: int, next_week: bool) -> date:
    if next_week:  # «в следующую пятницу» — пятница следующей календарной недели
        monday_next = base - timedelta(days=base.weekday()) + timedelta(days=7)
        return monday_next + timedelta(days=wd)
    delta = (wd - base.weekday()) % 7
    return base + timedelta(days=delta or 7)


def _with_year(base: date, day: int, month: int, year: int | None) -> date | None:
    try:
        if year:
            return date(year if year > 100 else 2000 + year, month, day)
        d = date(base.year, month, day)
        if d < base - timedelta(days=60):  # «до 15 января», письмо от декабря → следующий год
            d = date(base.year + 1, month, day)
        return d
    except ValueError:
        return None


# английские фразы о сроке (письма от иностранных заказчиков)
EN_WEEKDAYS = {"monday": 0, "tuesday": 1, "wednesday": 2, "thursday": 3, "friday": 4, "saturday": 5, "sunday": 6}
EN_MONTHS = {"jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
             "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12}
EN_NUM = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "ten": 10}


def _english(t: str, base: date) -> list[date]:
    found: list[date] = []
    if re.search(r"\b(early|late|mid|sometime|around|approximately|or)\b", t):
        return [base, base + timedelta(days=1)]  # размыто — вернём две даты, итог будет None
    for m in re.finditer(r"\b(next )?(monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b", t):
        found.append(_weekday(base, EN_WEEKDAYS[m[2]], next_week=bool(m[1])))
    if re.search(r"\btomorrow\b", t):
        found.append(base + timedelta(days=1))
    elif re.search(r"\b(today|eod|end of (the )?day)\b", t):
        found.append(base)
    month_re = r"(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?"
    for m in re.finditer(month_re + r" (\d{1,2})(?:st|nd|rd|th)?(?:,? (\d{4}))?", t):
        d = _with_year(base, int(m[2]), EN_MONTHS[m[1]], int(m[3]) if m[3] else None)
        if d:
            found.append(d)
    for m in re.finditer(r"\b(\d{1,2})(?:st|nd|rd|th)? (?:of )?" + month_re + r"(?: (\d{4}))?", t):
        d = _with_year(base, int(m[1]), EN_MONTHS[m[2]], int(m[3]) if m[3] else None)
        if d:
            found.append(d)
    for m in re.finditer(r"\b(?:within|in) (\d{1,2}|one|two|three|four|five|six|seven|ten) "
                         r"(business |working |calendar )?(days?|weeks?)\b", t):
        n = int(m[1]) if m[1].isdigit() else EN_NUM[m[1]]
        if m[3].startswith("week"):
            found.append(base + timedelta(weeks=n))
        elif m[2] and m[2].strip() in ("business", "working"):
            found.append(_add_workdays(base, n))
        else:
            found.append(base + timedelta(days=n))
    if re.search(r"end of (the |this )?week", t):
        found.append(base + timedelta(days=max(0, 4 - base.weekday())))
    if re.search(r"end of (the |this )?month", t):
        found.append(date(base.year, base.month, calendar.monthrange(base.year, base.month)[1]))
    return found


def resolve_due(text: str | None, base: date) -> date | None:
    """Дата по фразе срока относительно даты письма `base`. None — срока нет или неясен."""
    if not text:
        return None
    t = text.lower().replace("ё", "е").strip()
    t = re.sub(r"\s+", " ", t)
    if not t or any(v in t for v in VAGUE) and not re.search(r"\d", t):
        return None
    if re.search(r"\bили\b|\bлибо\b|\bпримерно\b|\bориентировочно\b", t):
        return None  # «до 10 или 12 декабря», «примерно к пятнице» — выбор не за нами

    found: list[date] = []

    # 12.12.2026, 12.12.26, 12.12
    for m in re.finditer(r"\b(\d{1,2})\.(\d{1,2})(?:\.(\d{2,4}))?\b", t):
        d = _with_year(base, int(m[1]), int(m[2]), int(m[3]) if m[3] else None)
        if d:
            found.append(d)
    # 2026-12-12
    for m in re.finditer(r"\b(\d{4})-(\d{2})-(\d{2})\b", t):
        d = _with_year(base, int(m[3]), int(m[2]), int(m[1]))
        if d:
            found.append(d)
    # 12 декабря (2026)
    for m in re.finditer(r"\b(\d{1,2})\s+" + MONTH_RE + r"(?:\s+(\d{4}))?", t):
        month = next(v for k, v in MONTHS.items() if m[2].startswith(k))
        d = _with_year(base, int(m[1]), month, int(m[3]) if m[3] else None)
        if d:
            found.append(d)

    if "послезавтра" in t:
        found.append(base + timedelta(days=2))
    elif "завтра" in t:
        found.append(base + timedelta(days=1))
    if re.search(r"\bсегодня\b", t):
        found.append(base)

    for m in re.finditer(r"(следующ\w+ )?" + WEEKDAY_RE, t):
        wd = next(v for k, v in WEEKDAYS.items() if m[2].startswith(k))
        found.append(_weekday(base, wd, next_week=bool(m[1])))

    # «в течение 3 рабочих дней», «через 5 дней», «в течение двух недель»
    for m in re.finditer(r"(?:в течение|через|за) " + NUM_RE + r" (рабоч\w+ |календарн\w+ )?(дн\w*|ден\w*|недел\w*)", t):
        n = _num(m[1])
        if m[3].startswith("недел"):
            found.append(base + timedelta(weeks=n))
        elif m[2] and m[2].startswith("рабоч"):
            found.append(_add_workdays(base, n))
        else:
            found.append(base + timedelta(days=n))
    if re.search(r"(в течение|через) недел", t):
        found.append(base + timedelta(weeks=1))

    if re.search(r"конц\w* (этой |текущей )?недели", t):
        found.append(base + timedelta(days=max(0, 4 - base.weekday())))  # пятница этой недели
    if re.search(r"конц\w* (этого |текущего )?месяца", t):
        found.append(date(base.year, base.month, calendar.monthrange(base.year, base.month)[1]))
    if re.search(r"конц\w* (этого |текущего )?года", t):
        found.append(date(base.year, 12, 31))

    found += _english(t, base)

    unique = sorted(set(found))
    if len(unique) != 1:  # ничего не нашли или несколько разных дат — неоднозначно
        return None
    return unique[0]
