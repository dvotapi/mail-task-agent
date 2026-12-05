"""Smoke-тест запущенного сервиса классификации.

    python -m mlops.smoke --url http://127.0.0.1:8001                    # с моделью: 2 платных запроса
    python -m mlops.smoke --url http://127.0.0.1:8001 --expect-fallback  # без ключа (CI): ответ keep от правила безопасности

Проверяет /health, /version, /predict на двух письмах, отказ на неверном запросе и заголовок X-Request-ID.
Код выхода 0 - всё в порядке, 1 - есть провалы.
"""
from __future__ import annotations

import argparse
import sys
import time

import httpx

PROMO = {"from": "Спортмастер <news@sportmaster.example>", "subject": "Скидки до 40% на лыжи",
         "body": "Только в эти выходные скидки до 40% на лыжи и ботинки."}
WORK = {"from": "Сергей Петров <s.petrov@uralvzryv.example>", "subject": "Допуск на карьер",
        "body": "Ирина, пришли до среды копию единой книжки взрывника, без неё не оформят допуск."}


def wait_ready(c: httpx.Client, seconds: float) -> None:
    deadline = time.time() + seconds
    while True:
        try:
            if c.get("/health").status_code == 200:
                return
        except httpx.TransportError:
            pass
        if time.time() > deadline:
            raise SystemExit("сервис не ответил на /health")
        time.sleep(1)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m mlops.smoke")
    ap.add_argument("--url", default="http://127.0.0.1:8001")
    ap.add_argument("--expect-fallback", action="store_true", help="модель недоступна: ждём keep с fallback")
    ap.add_argument("--wait", type=float, default=30, help="сколько секунд ждать запуска сервиса")
    args = ap.parse_args(argv)
    results: list[tuple[str, bool, str]] = []

    def check(name: str, ok: bool, detail: str = "") -> None:
        results.append((name, ok, detail))

    with httpx.Client(base_url=args.url, timeout=180, trust_env=False) as c:
        wait_ready(c, args.wait)
        h = c.get("/health").json()
        check("/health", h.get("status") == "ok", str(h))
        v = c.get("/version").json()
        check("/version", bool(v.get("classifier")) and v.get("registry_version") is not None,
              f"версия {v.get('registry_version')} {v.get('classifier')} {v.get('llm_model')}")

        r = c.post("/predict", json=PROMO, headers={"X-Request-ID": "smoke-1"})
        p = r.json() if r.status_code == 200 else {}
        check("/predict отвечает", r.status_code == 200 and r.headers.get("X-Request-ID") == "smoke-1",
              f"HTTP {r.status_code}, {p.get('latency_ms')} мс")
        if args.expect_fallback:
            check("без модели: keep от правила безопасности", p.get("label") == "keep" and p.get("fallback") is True,
                  f"{p.get('label')}, ошибка: {(p.get('error') or '')[:60]}")
        else:
            check("реклама -> скидки", p.get("label") == "INBOX|Скидки промокоды" and not p.get("error"),
                  f"{p.get('label')} ({p.get('confidence')})")
            w = c.post("/predict", json=WORK).json()
            check("поручение -> keep", w.get("label") == "keep" and not w.get("error"),
                  f"{w.get('label')} ({w.get('confidence')})")

        bad = c.post("/predict", json={"subject": "без отправителя"})
        check("неверный запрос -> 422", bad.status_code == 422, f"HTTP {bad.status_code}")
        big = c.post("/predict", json={**PROMO, "body": "x" * 100_001})
        check("слишком длинное письмо -> 422", big.status_code == 422, f"HTTP {big.status_code}")

    for name, ok, detail in results:
        print(f"{'OK  ' if ok else 'FAIL'} {name}: {detail}")
    failed = [n for n, ok, _ in results if not ok]
    print("smoke: " + ("пройден" if not failed else f"НЕ пройден ({len(failed)})"))
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
