"""V9: qc-audit listens to every shot. A shot without dialogue gets Gate 5C (stray speech); the ASR model runs on the
GPU when ctranslate2 can use it and falls back to CPU; the device is recorded in the audit report and timings.jsonl.
Whisper and ctranslate2 are stubbed: no model download, no GPU, no provider, no real project state."""
import os
import sys
import types
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from muse_studio.core import stage_timings
from muse_studio.core.film_qc_engine import FilmQCEngine
from muse_studio.tests.test_qc_audit_incremental import SCORES, _counting_eval, _project, _run
from muse_studio.tests.test_review6_fixes import _audit


# ---- fakes ----------------------------------------------------------------------------------------------------------
def _seg(text, prob=0.9, no_speech=0.05, logprob=-0.3):
    words = [SimpleNamespace(word=f" {w}", start=0.4 + i * 0.3, end=0.6 + i * 0.3, probability=prob)
             for i, w in enumerate(text.split())]
    return SimpleNamespace(text=text, words=words, no_speech_prob=no_speech, avg_logprob=logprob)


class _FakeModel:
    def __init__(self, segments):
        self.segments = segments
        self.calls = []

    def transcribe(self, audio, **kw):
        self.calls.append((audio, kw))
        return iter(self.segments), None


@pytest.fixture
def fresh_whisper(monkeypatch):
    """Empty ASR singleton, restored after the test."""
    monkeypatch.setattr(FilmQCEngine, "_whisper_model", None)
    monkeypatch.setattr(FilmQCEngine, "_whisper_device", None)
    monkeypatch.delenv(FilmQCEngine.ASR_DEVICE_ENV, raising=False)
    monkeypatch.delenv(FilmQCEngine.CUDA_DLL_DIRS_ENV, raising=False)


def _install_fakes(monkeypatch, n_cuda, cuda_fails, libs_ok=True):
    """Fake `ctranslate2` (n CUDA devices), cuBLAS/cuDNN loadability and `faster_whisper.WhisperModel` (CUDA warm-up
    raises when cuda_fails)."""
    built = []
    monkeypatch.setattr(FilmQCEngine, "_cuda_libs_loadable", staticmethod(lambda: libs_ok))

    class WhisperModel:
        def __init__(self, size, device="cpu", compute_type="int8"):
            built.append((device, compute_type))
            self.device = device

        def transcribe(self, audio, **kw):
            if self.device == "cuda" and cuda_fails:
                raise RuntimeError("Library cublas64_12.dll is not found or cannot be loaded")
            return iter([]), None

    monkeypatch.setitem(sys.modules, "ctranslate2", types.SimpleNamespace(get_cuda_device_count=lambda: n_cuda))
    monkeypatch.setitem(sys.modules, "faster_whisper", types.SimpleNamespace(WhisperModel=WhisperModel))
    return built


# ---- device choice ------------------------------------------------------------------------------------------------
def test_cuda_used_when_available(fresh_whisper, monkeypatch):
    built = _install_fakes(monkeypatch, n_cuda=1, cuda_fails=False)
    assert FilmQCEngine.get_whisper_model() is not None
    assert built == [("cuda", "float16")]
    assert FilmQCEngine.whisper_device() == "cuda:float16"


def test_cuda_warmup_failure_falls_back_to_cpu(fresh_whisper, monkeypatch, capsys):
    built = _install_fakes(monkeypatch, n_cuda=1, cuda_fails=True)
    assert FilmQCEngine.get_whisper_model() is not None
    assert built == [("cuda", "float16"), ("cpu", "int8")], "one CUDA attempt, then CPU"
    assert FilmQCEngine.whisper_device() == "cpu:int8"
    assert "cublas64_12" in capsys.readouterr().out


def test_no_cuda_device_goes_straight_to_cpu(fresh_whisper, monkeypatch):
    built = _install_fakes(monkeypatch, n_cuda=0, cuda_fails=False)
    FilmQCEngine.get_whisper_model()
    assert built == [("cpu", "int8")] and FilmQCEngine.whisper_device() == "cpu:int8"


def test_missing_cuda_libs_never_try_cuda(fresh_whisper, monkeypatch):
    """A CUDA warm-up without cuBLAS can hang rather than raise (seen in the dev venv): skip CUDA up front."""
    built = _install_fakes(monkeypatch, n_cuda=1, cuda_fails=True, libs_ok=False)
    FilmQCEngine.get_whisper_model()
    assert built == [("cpu", "int8")] and FilmQCEngine.whisper_device() == "cpu:int8"


def test_env_forces_cpu(fresh_whisper, monkeypatch):
    built = _install_fakes(monkeypatch, n_cuda=1, cuda_fails=False)
    monkeypatch.setenv(FilmQCEngine.ASR_DEVICE_ENV, "cpu")
    FilmQCEngine.get_whisper_model()
    assert built == [("cpu", "int8")] and FilmQCEngine.whisper_device() == "cpu:int8"


def test_cuda_dll_dirs_env_is_put_on_path(fresh_whisper, monkeypatch, tmp_path):
    dll_dir = tmp_path / "cublas" / "bin"
    dll_dir.mkdir(parents=True)
    monkeypatch.setenv(FilmQCEngine.CUDA_DLL_DIRS_ENV, str(dll_dir))
    monkeypatch.setenv("PATH", "X")
    assert str(dll_dir) in FilmQCEngine._register_cuda_dll_dirs()
    assert str(dll_dir) in os.environ["PATH"].split(os.pathsep)


def test_no_model_anywhere_reports_unavailable(fresh_whisper, monkeypatch):
    class Broken:
        def __init__(self, *a, **k):
            raise ImportError("no faster_whisper")

    monkeypatch.setitem(sys.modules, "ctranslate2", types.SimpleNamespace(get_cuda_device_count=lambda: 0))
    monkeypatch.setitem(sys.modules, "faster_whisper", types.SimpleNamespace(WhisperModel=Broken))
    assert FilmQCEngine.get_whisper_model() is None and FilmQCEngine.whisper_device() is None


# ---- Gate 5C: detect_stray_speech -------------------------------------------------------------------------------------
def _stray(monkeypatch, segments, rms_dbfs=-20.0, samples=None):
    model = _FakeModel(segments)
    monkeypatch.setattr(FilmQCEngine, "get_whisper_model", classmethod(lambda cls, *a, **k: model))
    pcm = np.zeros(16000 * 3, dtype=np.float32) if samples is None else samples
    monkeypatch.setattr(FilmQCEngine, "_decode_pcm16k", staticmethod(lambda p: pcm))
    return FilmQCEngine.detect_stray_speech(Path("clip.mp4"), rms_dbfs=rms_dbfs), model


def test_stray_speech_counts_confident_words_and_feeds_pcm(monkeypatch):
    res, model = _stray(monkeypatch, [_seg("get out of here now")])
    assert res["checked"] and res["confident_words"] == 5 and res["transcript"] == "get out of here now"
    audio, kw = model.calls[0]
    assert isinstance(audio, np.ndarray), "Whisper must get ffmpeg-decoded PCM, not a path"
    assert kw["vad_filter"] is True
    assert kw["beam_size"] == 1 and kw["temperature"] == 0.0, "no beam/temperature fallback: 15 s per clip on CPU"


def test_stray_speech_drops_whisper_silence_segments_and_low_prob_words(monkeypatch):
    res, _ = _stray(monkeypatch, [_seg("thank you", no_speech=0.9, logprob=-1.4), _seg("mm hmm", prob=0.2)])
    assert res["transcript"] == "mm hmm" and len(res["words"]) == 2 and res["confident_words"] == 0


def test_stray_speech_skips_silent_track_without_asr(monkeypatch):
    res, model = _stray(monkeypatch, [_seg("ghost words here")], rms_dbfs=-75.0)
    assert res == {**res, "checked": True, "skipped": "silent_track", "confident_words": 0}
    assert model.calls == []


def test_stray_speech_skips_clip_without_audio(monkeypatch):
    res, model = _stray(monkeypatch, [_seg("ghost words here")], samples=np.zeros(0, dtype=np.float32))
    assert res["skipped"] == "no_audio" and model.calls == []


def test_stray_speech_reports_missing_model(monkeypatch):
    monkeypatch.setattr(FilmQCEngine, "get_whisper_model", classmethod(lambda cls, *a, **k: None))
    res = FilmQCEngine.detect_stray_speech(Path("clip.mp4"), rms_dbfs=-20.0)
    assert res["checked"] is False and "unavailable" in res["error"]


# ---- Gate 5C wired into evaluate_generated_clip (synthetic ffmpeg clip, stubbed ASR) --------------------------------
@pytest.fixture(scope="module")
def silent_shot_clip(tmp_path_factory):
    from muse_studio.tests.test_v4_qc_engine import _make_panning_or_steady_clip
    clip, _ = _make_panning_or_steady_clip(tmp_path_factory.mktemp("v9") / "steady.mp4", duration_s=2.5)
    return clip


def _evaluate(monkeypatch, clip, segments, **shot_extra):
    model = _FakeModel(segments)
    monkeypatch.setattr(FilmQCEngine, "get_whisper_model", classmethod(lambda cls, *a, **k: model))
    shot = {"id": "SH_SILENT", "action_summary": "Brianna walks across corridor.", **shot_extra}
    return FilmQCEngine.evaluate_generated_clip(clip, shot, min_duration_s=2.0), model


def test_silent_shot_with_clear_speech_is_rejected(monkeypatch, silent_shot_clip):
    res, model = _evaluate(monkeypatch, silent_shot_clip, [_seg("get out of my way")])
    assert len(model.calls) == 1
    assert any(d.startswith("DEFECT_STRAY_SPEECH") for d in res["defects"]) and res["verdict"] == "REJECT"
    assert res["metrics"]["stray_speech_qc"]["confident_words"] == 5


def test_silent_shot_keeps_trim_window_when_speech_is_heard(monkeypatch, silent_shot_clip):
    """Stray words must not become a dialogue window (trim, lip-sync, defensive cut stay as for a silent shot)."""
    quiet, _ = _evaluate(monkeypatch, silent_shot_clip, [])
    loud, _ = _evaluate(monkeypatch, silent_shot_clip, [_seg("get out of my way")])
    for key in ("trim_in_s", "trim_out_s"):
        assert quiet["metrics"].get(key) == loud["metrics"].get(key)
    assert "native_dialogue_qc" not in loud["metrics"] or not loud["metrics"]["native_dialogue_qc"]


def test_few_or_unsure_words_only_warn(monkeypatch, silent_shot_clip):
    res, _ = _evaluate(monkeypatch, silent_shot_clip, [_seg("hey", prob=0.9), _seg("uh huh", prob=0.3)])
    assert not any(d.startswith("DEFECT_STRAY_SPEECH") for d in res["defects"])
    assert any(w.startswith("STRAY_SPEECH_WARNING") for w in res["warnings"])


@pytest.mark.parametrize("heard", [
    "One, two, three, four, one, one, two.",  # punches / footsteps (farmer25 S303)
    "Ha ha ha ha ha ha ha ha!",  # laughter (S524)
    "B-B-B-B-B-B!",  # heavy bag (S609)
])
def test_whisper_noise_hallucinations_only_warn(monkeypatch, silent_shot_clip, heard):
    res, _ = _evaluate(monkeypatch, silent_shot_clip, [_seg(heard, prob=0.95)])
    assert not any(d.startswith("DEFECT_STRAY_SPEECH") for d in res["defects"])
    assert len(res["metrics"]["stray_speech_qc"]["lexical_words"]) < 3
    assert any(w.startswith("STRAY_SPEECH_WARNING") for w in res["warnings"])


def test_mostly_unsure_hallucination_only_warns(monkeypatch, silent_shot_clip):
    """Farmer25 S919: 3 confident lexical words, but 9 of 12 words unsure -> Whisper's stock hallucination."""
    segs = [_seg("I'm going to", prob=0.12), _seg("go ahead", prob=0.93), _seg("and get a", prob=0.13),
            _seg("little", prob=0.78), _seg("bit of a", prob=0.10)]
    res, _ = _evaluate(monkeypatch, silent_shot_clip, segs)
    assert len(res["metrics"]["stray_speech_qc"]["lexical_words"]) >= 3
    assert not any(d.startswith("DEFECT_STRAY_SPEECH") for d in res["defects"])
    assert any(w.startswith("STRAY_SPEECH_WARNING") for w in res["warnings"])


def test_repetition_loop_segments_are_dropped(monkeypatch):
    loop = _seg("I'm not going to do this. " * 6, prob=0.95)
    loop.compression_ratio = 4.1
    res, _ = _stray(monkeypatch, [loop])
    assert res["checked"] and res["words"] == [] and res["confident_words"] == 0


def test_low_probability_words_alone_are_not_reported(monkeypatch, silent_shot_clip):
    res, _ = _evaluate(monkeypatch, silent_shot_clip, [_seg("you", prob=0.02), _seg("that was fun", prob=0.1)])
    assert not [x for x in res["defects"] + res["warnings"] if "STRAY_SPEECH" in x]


def test_allow_background_speech_downgrades_to_warning(monkeypatch, silent_shot_clip):
    res, _ = _evaluate(monkeypatch, silent_shot_clip, [_seg("final boarding call for flight nine")],
                       allow_background_speech=True)
    assert not any(d.startswith("DEFECT_STRAY_SPEECH") for d in res["defects"])
    assert any(w.startswith("STRAY_SPEECH_WARNING") for w in res["warnings"])


def test_quiet_silent_shot_passes_gate_5c(monkeypatch, silent_shot_clip):
    res, _ = _evaluate(monkeypatch, silent_shot_clip, [])
    assert not [x for x in res["defects"] + res["warnings"] if "STRAY_SPEECH" in x]
    assert res["metrics"]["stray_speech_qc"]["checked"] is True


# ---- qc-audit: device recorded, cache means no second transcription --------------------------------------------------
def test_qc_audit_records_asr_device_in_report_and_timings(tmp_path: Path, monkeypatch, capsys):
    proj, _, _ = _project(tmp_path)
    _counting_eval(monkeypatch, SCORES)
    monkeypatch.setattr(FilmQCEngine, "get_whisper_model", classmethod(lambda cls, *a, **k: object()))
    monkeypatch.setattr(FilmQCEngine, "_whisper_device", "cuda:float16")
    assert _run(proj, capsys) == 0
    assert _audit(proj)["qc_cache"]["asr_device"] == "cuda:float16"
    row = [r for r in stage_timings.read_rows(proj) if r.get("stage") == "qc_audit"][-1]
    assert row["asr_device"] == "cuda:float16" and row["qc_evaluated"] == 2 and row["qc_full"] is False


def test_cached_run_does_not_load_or_run_asr(tmp_path: Path, monkeypatch, capsys):
    proj, _, _ = _project(tmp_path)
    calls = _counting_eval(monkeypatch, SCORES)
    loads = []
    monkeypatch.setattr(FilmQCEngine, "get_whisper_model", classmethod(lambda cls, *a, **k: loads.append(1)))
    assert _run(proj, capsys) == 0
    assert len(calls) == 2
    calls.clear()
    assert _run(proj, capsys) == 0  # canonical copies are byte-identical: all reused
    assert _run(proj, capsys) == 0
    assert calls == [] and loads == [], "an unchanged clip was evaluated (and transcribed) again"
    row = [r for r in stage_timings.read_rows(proj) if r.get("stage") == "qc_audit"][-1]
    assert row["qc_evaluated"] == 0 and row.get("asr_device") is None


def test_engine_version_bumped_for_gate_5c():
    """Gate 5C changes verdicts for the same clip: cached V1 results must not be reused."""
    assert FilmQCEngine is not None
    from muse_studio.core import film_qc_engine
    assert film_qc_engine.QC_ENGINE_VERSION != "2026-11-24.1"
