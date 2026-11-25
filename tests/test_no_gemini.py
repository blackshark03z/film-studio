"""Owner 2026-11-25: no Gemini/agy call may leave this project. Every Gemini path refuses the real network."""
import sys
import urllib.request

import pytest

from film_pipeline import no_gemini
from film_pipeline.gemini_semantic import GeminiSemanticQCEvaluator
from film_pipeline.no_gemini import GeminiDisabled
from film_pipeline.qc_media import gemini_advisory, list_gemini_models


@pytest.fixture
def real_urlopen_trap(monkeypatch):
    """Keep the real urlopen in place for the guard, but make sure nothing actually reaches the network."""
    calls = []
    real = no_gemini._REAL_URLOPEN

    def trap(*args, **kwargs):
        calls.append(args)
        raise AssertionError("a real network call was attempted")

    # the guard compares against the captured real function: point both at the trap so "real" means the trap
    monkeypatch.setattr(no_gemini, "_REAL_URLOPEN", trap)
    monkeypatch.setattr(urllib.request, "urlopen", trap)
    yield calls
    assert urllib.request.urlopen is trap and real is not None


def _key(tmp_path):
    key = tmp_path / "key.txt"
    key.write_text("test-key", encoding="utf-8")
    return key


def test_guard_refuses_the_real_transport_and_names_the_rule():
    with pytest.raises(GeminiDisabled, match="GEMINI_DISABLED"):
        no_gemini.refuse_real_call("probe")


def test_list_models_is_refused_before_any_network(tmp_path, real_urlopen_trap):
    with pytest.raises(GeminiDisabled):
        list_gemini_models(_key(tmp_path))
    assert real_urlopen_trap == []


def test_advisory_is_refused_before_any_network(tmp_path, real_urlopen_trap):
    with pytest.raises(GeminiDisabled):
        gemini_advisory(object(), [], key_file=_key(tmp_path), model="gemini-x")
    assert real_urlopen_trap == []


def test_semantic_evaluator_is_refused_before_any_network(tmp_path, real_urlopen_trap):
    request = type("R", (), {"request_id": "r", "dimensions": [], "frames": [], "requirements": {}})()
    with pytest.raises(GeminiDisabled):
        GeminiSemanticQCEvaluator(_key(tmp_path), model="gemini-x").evaluate(request)
    assert real_urlopen_trap == []


def test_script_ingestor_never_calls_gemini_even_with_a_key(monkeypatch):
    from muse_studio.core.script_ingestor import ScriptIngestor
    monkeypatch.setenv("GEMINI_API_KEY", "x")
    monkeypatch.setenv("GOOGLE_API_KEY", "x")
    monkeypatch.setitem(sys.modules, "google.genai", None)   # any import attempt would raise ImportError
    assert ScriptIngestor._call_gemini_llm("INT. ROOM - DAY\nA man sits.", {"visual_style": "x"}) is None
