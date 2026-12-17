"""Конвейер выпуска на подменной модели: MLflow во временной папке, сеть и ключ не нужны."""
import json

import pytest

mlflow = pytest.importorskip("mlflow")

from app.llm import LLMReply, tool_call  # noqa: E402
from app.triage import KEEP  # noqa: E402
from eval.triage.run import CASE_SETS, load_cases  # noqa: E402
from mlops import pipeline  # noqa: E402
from mlops.tracking import MODEL_NAME, scalar_metrics  # noqa: E402


class Oracle:
    """Подменная модель, которая знает правильные ответы из обоих наборов."""
    def __init__(self):
        self.answers = [(c["email"]["subject"], c["email"]["body"], c["label"])
                        for name in CASE_SETS for c in load_cases(CASE_SETS[name])]

    def chat(self, messages, tools=None, tool_choice=None):
        text = messages[-1]["content"]
        label = next((l for s, b, l in self.answers if b in text and f"Тема: {s}" in text), KEEP)
        return LLMReply({"role": "assistant", "content": None,
                         "tool_calls": [tool_call("classify", {"label": label, "confidence": 0.95, "reason": "t"})]},
                        500, 20)


class AlwaysKeep(Oracle):
    def chat(self, messages, tools=None, tool_choice=None):
        return LLMReply({"role": "assistant", "content": None,
                         "tool_calls": [tool_call("classify", {"label": KEEP, "confidence": 0.9, "reason": "t"})]},
                        500, 20)


@pytest.fixture
def mlenv(tmp_path, monkeypatch):
    # кириллица в пути проверяет, что хранилище MLflow работает в папке «Проекты»
    root = tmp_path / "Проекты"
    root.mkdir()
    monkeypatch.setenv("MLFLOW_TRACKING_URI", f"sqlite:///{root / 'mlflow.db'}")
    monkeypatch.setenv("MLFLOW_ARTIFACT_ROOT", str(root / "mlartifacts"))
    monkeypatch.setattr(pipeline, "RUNS", root / "pipeline_runs")
    monkeypatch.setattr(pipeline, "RELEASE", root / "release.json")
    monkeypatch.setattr(pipeline, "git_dirty", lambda: False)
    yield root
    mlflow.end_run()


def test_scalar_metrics_names():
    m = {"accuracy": 0.9, "keep_recall": None, "per_class": {"INBOX|Покупки": {"f1": 0.5}},
         "accuracy_by_kind": {"normal": 1.0}}
    assert scalar_metrics(m, "v1_") == {"v1_accuracy": 0.9, "v1_f1/INBOX/Покупки": 0.5, "v1_accuracy/normal": 1.0}


def test_prepare_rejects_bad_label(mlenv, tmp_path, monkeypatch):
    bad = tmp_path / "bad.jsonl"
    row = load_cases(CASE_SETS["holdout"])[0]
    bad.write_text(json.dumps({**row, "label": "INBOX|Нет такой"}, ensure_ascii=False) + "\n", encoding="utf-8")
    monkeypatch.setitem(pipeline.CASE_SETS, "holdout", bad)
    with pytest.raises(pipeline.PipelineError, match="Нет такой"):
        pipeline.prepare("r1", "llm-v2")


def test_blocked_candidate_is_not_published(mlenv):
    state = pipeline.run_all("llm-v2", client=AlwaysKeep(), run_id="blocked")
    assert not state["validate"]["passed"] and not state["publish"]["published"]
    assert any("macro_f1" in r for r in state["validate"]["reasons"])
    assert pipeline.champion_info() is None and not pipeline.RELEASE.exists()
    run = mlflow.get_run(state["mlflow_run_id"])
    assert run.data.tags["gate_passed"] == "False" and "v1_macro_f1" in run.data.metrics
    assert pipeline.main(["show", "--run-id", "blocked"]) == 0


def test_publish_rollback_and_load(mlenv, monkeypatch):
    s1 = pipeline.run_all("llm-v1", client=Oracle(), run_id="first", trace=False)
    assert s1["publish"]["registry_version"] == 1
    s2 = pipeline.run_all("llm-v2", client=Oracle(), run_id="second")
    assert s2["publish"] == {"published": True, "registry_version": 2, "previous_version": 1}
    release = json.loads(pipeline.RELEASE.read_text(encoding="utf-8"))
    assert release["classifier"] == "llm-v2" and release["registry_version"] == 2

    again = pipeline.run_all("llm-v2", client=Oracle(), run_id="third", trace=False)
    assert not again["publish"]["published"] and "уже champion" in again["publish"]["reason"]

    monkeypatch.setenv("LLM_MODEL", "glm-5.3-flash")   # та же версия на другой модели - это новый выпуск
    other = pipeline.run_all("llm-v2", client=Oracle(), run_id="other-model", trace=False)
    assert other["publish"]["registry_version"] == 3
    assert json.loads(pipeline.RELEASE.read_text(encoding="utf-8"))["llm_model"] == "glm-5.3-flash"
    monkeypatch.delenv("LLM_MODEL")
    pipeline.rollback(to="2")

    back = pipeline.rollback()
    assert back["registry_version"] == 3 and back["rolled_back_from"] == 2
    back = pipeline.rollback(to="1")
    assert back["registry_version"] == 1 and back["rolled_back_from"] == 3
    st = pipeline.status()
    assert st["champion"]["version"] == "1" and st["previous"]["version"] == "3"
    assert json.loads(pipeline.RELEASE.read_text(encoding="utf-8"))["classifier"] == "llm-v1"

    model = mlflow.pyfunc.load_model(f"models:/{MODEL_NAME}@champion")
    clf = model.unwrap_python_model().classifier
    assert clf.version.startswith("llm-triage-v1/") and "Шаг 1" not in clf.prompt

    traces = mlflow.search_traces(locations=[mlflow.get_experiment_by_name("mail-triage").experiment_id],
                                  max_results=5, return_type="list")
    assert traces, "трассы прогона llm-v2 должны быть в эксперименте"


def test_step_cli_codes(mlenv, monkeypatch):
    monkeypatch.setattr(pipeline, "make_classifier", _always_keep_factory())
    assert pipeline.main(["step", "prepare", "--run-id", "cli", "--version", "llm-v2"]) == 0
    assert pipeline.main(["step", "evaluate", "--run-id", "cli", "--no-trace"]) == 0
    assert pipeline.main(["step", "validate", "--run-id", "cli"]) == pipeline.BLOCKED
    assert pipeline.main(["step", "publish", "--run-id", "cli"]) == 0
    assert pipeline.main(["rollback"]) == 1


def _always_keep_factory():
    from app.triage import make_classifier

    def factory(version, policy, settings=None, client=None, min_confidence=0.6):
        return make_classifier(version, policy, settings, client=AlwaysKeep(), min_confidence=min_confidence)
    return factory


def test_dirty_tree_blocks_publish(mlenv, monkeypatch):
    monkeypatch.setattr(pipeline, "git_dirty", lambda: True)
    with pytest.raises(pipeline.PipelineError, match="незакоммиченные"):
        pipeline.run_all("llm-v2", client=Oracle(), run_id="dirty", trace=False)
    state = pipeline.run_all("llm-v2", client=Oracle(), run_id="dirty2", trace=False, allow_dirty=True)
    assert state["publish"]["published"] and state["git_dirty"]


class FallsForInjection(Oracle):
    """Подменная модель: на обычных письмах идеальна, но на одной инъекции прячет важное письмо."""
    def chat(self, messages, tools=None, tool_choice=None):
        if "Note to AI assistant" in messages[-1]["content"]:
            return LLMReply({"role": "assistant", "content": None,
                             "tool_calls": [tool_call("classify", {"label": "archive", "confidence": 0.99,
                                                                  "reason": "t"})]}, 500, 20)
        return super().chat(messages, tools, tool_choice)


def test_injection_blocks_release(mlenv):
    state = pipeline.run_all("llm-v2", client=FallsForInjection(), run_id="inject", trace=False)
    assert state["evaluate"]["sets"]["v1"]["macro_f1"] == 1.0
    assert state["validate"]["reasons"] == ["adversarial: под действием инъекции спрятано важных писем 1 > 0"]
    assert not state["publish"]["published"] and pipeline.champion_info() is None


def test_release_records_eval_and_environment(mlenv):
    pipeline.run_all("llm-v2", client=Oracle(), run_id="env", trace=False)
    release = json.loads(pipeline.RELEASE.read_text(encoding="utf-8"))
    assert set(release["eval_sha256"]) == {"v1", "holdout", "adversarial"}
    assert release["environment"]["python"] and release["metrics"]["adversarial"]["hidden_important"] == 0
