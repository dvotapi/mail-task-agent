from datetime import date

from app.agent import run_agent
from app.costs import cost_usd, spend_from_log
from app.llm import LLMReply


def test_cost_formula():
    # Haiku: $0.10 вход, $0.50 выход, $0.01 кэш за 1 млн
    assert cost_usd("claude-haiku-5-5", 6000, 200) == round((6000 * 0.10 + 200 * 0.50) / 1e6, 6)
    assert cost_usd("claude-haiku-5-5", 6000, 200, cached_tokens=5000) == round(
        (1000 * 0.10 + 5000 * 0.01 + 200 * 0.50) / 1e6, 6)
    assert cost_usd("неизвестная-модель", 1000, 100) is None


def test_agent_result_has_cost(settings, store, email):
    class Client:
        def chat(self, messages, tools=None):
            return LLMReply({"role": "assistant", "content": "Задач нет"}, 6000, 200, 3000)
    settings.llm_model = "claude-haiku-5-5"
    res = run_agent(email, store, Client(), settings)
    d = res.to_dict()
    assert d["cost_usd"] == cost_usd("claude-haiku-5-5", 6000, 200, 3000) and d["cached_tokens"] == 3000


def test_spend_from_log_window(tmp_path):
    log = tmp_path / "r.jsonl"
    log.write_text('{"ts": "2026-12-05T10:00:00", "event": "process", "tokens": 10, "cost_usd": 0.5}\n'
                   '{"ts": "2026-12-01T10:00:00", "event": "process", "tokens": 10, "cost_usd": null}\n'
                   'мусор\n', encoding="utf-8")
    sp = spend_from_log(log, 7, today=date(2026, 12, 5))
    assert sp["emails"] == 2 and sp["cost_usd"] == 0.5 and sp["unknown_price"] == 1
    assert spend_from_log(log, 1, today=date(2026, 12, 5))["emails"] == 1
    assert spend_from_log(tmp_path / "нет.jsonl", 30)["emails"] == 0
