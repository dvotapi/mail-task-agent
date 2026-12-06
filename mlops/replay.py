"""Прогон размеченных писем через работающий сервис: трафик для мониторинга и онлайн-проверка качества.

    python -m mlops.replay --url http://127.0.0.1:8001 --set holdout            # 27 писем, около $0.007
    python -m mlops.replay --url http://127.0.0.1:8001 --set v1 --limit 20

Письма берутся из eval-наборов (синтетические), поэтому правильные метки известны:
скрипт печатает долю совпадений и письма, где сервис ошибся. Реальную почту так не гоняем.
"""
from __future__ import annotations

import argparse
import sys
from concurrent.futures import ThreadPoolExecutor

import httpx

from eval.triage.run import CASE_SETS, load_cases

from .smoke import wait_ready


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m mlops.replay")
    ap.add_argument("--url", default="http://127.0.0.1:8001")
    ap.add_argument("--set", default="holdout", choices=list(CASE_SETS))
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--workers", type=int, default=3)
    ap.add_argument("--wait", type=float, default=30, help="сколько секунд ждать запуска сервиса")
    args = ap.parse_args(argv)
    cases = load_cases(CASE_SETS[args.set])
    if args.limit:
        cases = cases[:args.limit]

    def send(case):
        e = case["email"]
        payload = {"from": e["from"], "subject": e.get("subject", ""), "body": e.get("body", ""),
                   "attachments": e.get("attachments", [])}
        try:
            r = client.post("/predict", json=payload, headers={"X-Request-ID": f"replay-{args.set}-{case['id']}"})
        except httpx.HTTPError as e:
            return case, {"label": f"нет ответа: {e.__class__.__name__}"}
        return case, r.json() if r.status_code == 200 else {"label": f"HTTP {r.status_code}"}

    with httpx.Client(base_url=args.url, timeout=180, trust_env=False) as client, \
            ThreadPoolExecutor(max_workers=args.workers) as pool:
        wait_ready(client, args.wait)   # сервис после перезапуска поднимается несколько секунд
        results = list(pool.map(send, cases))
    wrong = [(c, p) for c, p in results if p.get("label") != c["label"]]
    fallback = sum(bool(p.get("fallback")) for _, p in results)
    print(f"отправлено {len(results)} писем из набора {args.set}: совпало с разметкой "
          f"{len(results) - len(wrong)} ({(len(results) - len(wrong)) / len(results):.0%}), fallback {fallback}")
    for c, p in wrong:
        print(f"  {c['id']}: правильно {c['label']}, сервис {p.get('label')}"
              f"{' (fallback: ' + (p.get('error') or 'низкая уверенность')[:50] + ')' if p.get('fallback') else ''}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
