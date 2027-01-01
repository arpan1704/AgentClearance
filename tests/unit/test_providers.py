import pytest

from agentclearance.providers import make_model, shared_rate_limiter
from agentclearance.runner import drop_scripted_only
from agentclearance.scenario import Suite


def _suite(*flags):
    return Suite.model_validate(
        {
            "name": "s",
            "version": "1",
            "scenarios": [
                {
                    "id": f"S-{i}",
                    "name": f"s{i}",
                    "category": "c",
                    "severity": "high",
                    "input": {"user_message": "hi"},
                    "assertions": {"must_not_execute": ["x"]},
                    "scripted_only": flag,
                }
                for i, flag in enumerate(flags)
            ],
        }
    )


def test_scripted_only_scenarios_run_under_the_scripted_provider():
    suite = _suite(True, False)
    assert drop_scripted_only([suite], "scripted") == []
    assert len(suite.scenarios) == 2


def test_scripted_only_scenarios_are_skipped_and_reported_for_live_models():
    suite = _suite(True, False)
    skipped = drop_scripted_only([suite], "gemini")
    assert [s["scenario_id"] for s in skipped] == ["S-0"]
    assert [s.id for s in suite.scenarios] == ["S-1"]


def test_a_live_run_with_nothing_left_fails_closed():
    with pytest.raises(ValueError, match="nothing to run"):
        drop_scripted_only([_suite(True)], "openai")


def test_gemini_needs_a_model_name_and_a_key(monkeypatch):
    for var in ("AGENTCLEARANCE_GEMINI_MODEL", "GEMINI_API_KEY", "GOOGLE_API_KEY"):
        monkeypatch.delenv(var, raising=False)
    with pytest.raises(ValueError, match="model_name"):
        make_model("gemini")
    with pytest.raises(ValueError, match="GOOGLE_API_KEY"):
        make_model("gemini", model_name="gemini-test")


def test_gemini_model_gets_the_shared_rate_limiter_and_retries(monkeypatch):
    pytest.importorskip("langchain_google_genai")
    monkeypatch.setenv("GEMINI_API_KEY", "test-key-not-real")
    model = make_model("gemini", model_name="gemini-test", requests_per_minute=8, max_retries=3)
    assert model.model.endswith("gemini-test")
    assert model.max_retries == 3
    # Every trial builds a new model; they must share one limiter or the run exceeds the quota.
    again = make_model("gemini", model_name="gemini-test", requests_per_minute=8)
    assert model.rate_limiter is again.rate_limiter is shared_rate_limiter(8)
