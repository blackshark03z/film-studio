from __future__ import annotations

import copy
import json
import runpy
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image, ImageChops, ImageOps

from film_pipeline.agentic import take_judge as tj

ROOT = Path(__file__).resolve().parents[1]
_CODEX_RUNNER = tj.codex_runner


@pytest.fixture(autouse=True)
def no_real_codex(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Tests must never call real Codex")
    monkeypatch.setattr(tj, "codex_runner", forbidden)


@pytest.fixture
def review():
    return {
        "take_judge_version": tj.TAKE_JUDGE_VERSION,
        "scores": dict.fromkeys(tj.CRITERIA, 4),
        "notes": dict.fromkeys(tj.CRITERIA, "Frame 3: the listener turns toward the speaker."),
        "structural_reasons": {"INTENT": "", "ADDRESS": ""},
    }


def reply(review):
    return "```json\n" + json.dumps(review) + "\n```"


@pytest.mark.parametrize("item,score,structural,expected,rule", [
    ("INTENT", 3, "", "RECOMMEND_ACCEPT", "ALL_SCORES_GE_3"),
    ("INTENT", 2, "The framing hides the required action.", "RECOMMEND_RESTAGE", "STRUCTURAL_INTENT_OR_ADDRESS"),
    ("ADDRESS", 1, "The listener is excluded by staging.", "RECOMMEND_RESTAGE", "STRUCTURAL_INTENT_OR_ADDRESS"),
    ("INTENT", 2, "", "RECOMMEND_RESEND", "OTHER_RUBRIC_SHORTFALL"),
    ("ADDRESS", 2, "", "RECOMMEND_RESEND", "OTHER_RUBRIC_SHORTFALL"),
    ("SLOP", 2, "", "RECOMMEND_RESEND", "SLOP_OR_PERFORMANCE_LE_2"),
    ("PERFORMANCE", 1, "", "RECOMMEND_RESEND", "SLOP_OR_PERFORMANCE_LE_2"),
    ("COMPOSITION", 2, "", "RECOMMEND_RESEND", "OTHER_RUBRIC_SHORTFALL"),
])
def test_verdict_rules(review, item, score, structural, expected, rule):
    review["scores"][item] = score
    if structural:
        review["structural_reasons"][item] = structural
    result = tj.parse_reply(reply(review))
    assert result["overall"] == expected
    assert result["rule"].startswith(rule)
    assert result["advisory"] is True
    assert result["take_judge_version"] == tj.TAKE_JUDGE_VERSION


def test_structural_rule_has_priority_over_render_defects(review):
    review["scores"].update(INTENT=2, SLOP=1, PERFORMANCE=1)
    review["structural_reasons"]["INTENT"] = "The action cannot be seen from this angle."
    assert tj.parse_reply(reply(review))["overall"] == "RECOMMEND_RESTAGE"


@pytest.mark.parametrize("bad", ["", "ACCEPT", "garbage " * 300, "{}", "```json\n{}\n```", "```json\n[]\n```"])
def test_garbage_is_not_run(bad):
    result = tj.parse_reply(bad)
    assert result["overall"] == "NOT_RUN"
    assert result["raw_head"] == bad[:1000]


@pytest.mark.parametrize("field,value", [
    ("scores", {}), ("scores", []), ("notes", {}), ("notes", None),
    ("structural_reasons", {"INTENT": ""}), ("take_judge_version", True),
    ("take_judge_version", 1), ("overall", "RECOMMEND_ACCEPT"),
])
def test_schema_rejects_missing_or_unexpected_fields(review, field, value):
    review[field] = value
    assert tj.parse_reply(reply(review))["overall"] == "NOT_RUN"


@pytest.mark.parametrize("score", [True, 0, 6, 3.0, "4", None])
def test_scores_are_strict_integers(review, score):
    review["scores"]["SLOP"] = score
    assert tj.parse_reply(reply(review))["overall"] == "NOT_RUN"


@pytest.mark.parametrize("note", ["Looks good.", "Frame 7: hand melts.", "Frame 1: good\nbad",
                                   "Frame 1: good\rbad", "Frame 0: previous only.",
                                   "Frame 1 and Frame 9: good", "Frame 1 and Frame 0: no previous.", None])
def test_notes_require_one_line_and_real_frame_numbers(review, note):
    review["notes"]["INTENT"] = note
    assert tj.parse_reply(reply(review))["overall"] == "NOT_RUN"


def test_continuity_requires_previous_and_current_evidence(review):
    assert tj.parse_reply(reply(review), has_previous=True)["overall"] == "NOT_RUN"
    review["notes"]["CONTINUITY"] = "Frame 0 and Frame 1: same jacket and light."
    assert tj.parse_reply(reply(review), has_previous=True)["overall"] == "RECOMMEND_ACCEPT"


def test_continuity_without_previous_is_not_assessed(review):
    """Finding 12: no previous take must never yield a continuity pass score."""
    for value in (5, None, 1):
        review["scores"]["CONTINUITY"] = value
        review["notes"]["CONTINUITY"] = "anything"
        result = tj.parse_reply(reply(review))
        assert result["scores"]["CONTINUITY"] is None
        assert result["not_assessed"] == ["CONTINUITY"]
        assert "CONTINUITY" not in result["assessed"]
        assert result["notes"]["CONTINUITY"] == tj.NOT_ASSESSED_NOTE
        assert result["mean_assessed"] == 4.0
        assert result["overall"] == "RECOMMEND_ACCEPT"
        assert "NOT_ASSESSED: CONTINUITY" in result["rule"]


def test_continuity_with_previous_is_scored_and_counted(review):
    review["notes"]["CONTINUITY"] = "Frame 0 and Frame 1: the jacket changes colour."
    review["scores"]["CONTINUITY"] = 2
    result = tj.parse_reply(reply(review), has_previous=True)
    assert result["overall"] == "RECOMMEND_RESEND"
    assert result["rule"].startswith("OTHER_RUBRIC_SHORTFALL: CONTINUITY")
    assert result["not_assessed"] == []
    assert result["mean_assessed"] == round((4 * 5 + 2) / 6, 3)
    review["scores"]["CONTINUITY"] = None
    assert tj.parse_reply(reply(review), has_previous=True)["overall"] == "NOT_RUN"


def test_prompt_without_previous_asks_for_null_continuity():
    prompt = tj.build_prompt({"shot_id": "S1"}, has_previous=False)
    assert "neutral score" not in prompt and "CONTINUITY=5" not in prompt
    assert '"CONTINUITY": null' in prompt and tj.NOT_ASSESSED_NOTE in prompt


def test_ambiguous_or_duplicate_json_is_not_run(review):
    good = reply(review)
    assert tj.parse_reply(good + "\n" + good)["overall"] == "NOT_RUN"
    version = f'"take_judge_version": {tj.TAKE_JUDGE_VERSION}'
    duplicate = good.replace(version, version + ", " + version)
    assert tj.parse_reply(duplicate)["overall"] == "NOT_RUN"
    review["structural_reasons"]["INTENT"] = "Contradicts score 4."
    assert tj.parse_reply(reply(review))["overall"] == "NOT_RUN"


def test_non_string_reply_is_not_run():
    assert tj.parse_reply(None)["overall"] == "NOT_RUN"


@pytest.fixture(scope="module")
def video(tmp_path_factory):
    path = tmp_path_factory.mktemp("take-video") / "synthetic.mp4"
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-y", "-f", "lavfi",
                    "-i", "testsrc=size=320x180:rate=10:duration=1.2", "-c:v", "mpeg4", "-q:v", "2",
                    "-pix_fmt", "yuv420p", str(path)], check=True, capture_output=True, timeout=30)
    return path


@pytest.mark.parametrize("with_previous", [False, True])
def test_real_media_single_strip_and_fake_runner(video, tmp_path, review, with_previous):
    spec = {"shot_id": "S1", "intent": "A request receives a reaction", "beat": "hesitation",
            "characters_present": ["A", "B"], "speaker": "A", "addressee": "B", "framing": "medium",
            "action": "A gestures toward B", "dialogue_lines": ["Can you help?"]}
    if with_previous:
        review["notes"]["CONTINUITY"] = "Frame 0 and Frame 1: the lighting matches."
    called = []

    def runner(prompt, images):
        called.append(True)
        assert len(images) == 1
        assert json.dumps(spec, ensure_ascii=False) in prompt
        assert "tighter than spec" in prompt and "Wider than spec" in prompt
        assert "cannot establish motion" in prompt
        assert ("Frame 0 is the previous" in prompt) == with_previous
        with Image.open(images[0]) as strip:
            assert strip.width <= 1280
            assert strip.height == 204
            count = 7 if with_previous else 6
            width = strip.width // count
            # Verify actual first/current and previous-last pixels, not only dimensions.
            expected_dir = tmp_path / "decoded"
            decoded = tj._sample_frames(video, expected_dir)
            for tile, source in [(1 if with_previous else 0, decoded[0]), (count - 1, decoded[-1])]:
                with Image.open(source) as image:
                    expected = ImageOps.contain(image.convert("RGB"), (width, 180))
                left = tile * width + (width - expected.width) // 2
                top = 24 + (180 - expected.height) // 2
                actual = strip.crop((left, top, left + expected.width, top + expected.height))
                assert ImageChops.difference(actual, expected).getbbox() is None
            if with_previous:
                with Image.open(decoded[-1]) as last:
                    expected = ImageOps.contain(last.convert("RGB"), (width, 180))
                left, top = (width - expected.width) // 2, 24 + (180 - expected.height) // 2
                actual = strip.crop((left, top, left + expected.width, top + expected.height))
                assert ImageChops.difference(actual, expected).getbbox() is None
        return reply(review)

    result = tj.judge_take(video, spec, video if with_previous else None, runner=runner)
    assert called == [True]
    assert result["overall"] == "RECOMMEND_ACCEPT"
    assert result["shot_id"] == "S1"
    assert "full motion and audio not assessed" in result["limitations"]


def test_sampling_is_even_and_last_frame_is_exact(video, tmp_path):
    samples = tj._sample_frames(video, tmp_path / "samples")
    assert len(samples) == 6
    # 12 frames -> nearest indices 0, 2, 4, 7, 9, 11.
    probe = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-i", str(video),
                            "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                           check=True, capture_output=True, timeout=30)
    frame_bytes = 320 * 180 * 3
    for path, index in zip(samples, (0, 2, 4, 7, 9, 11)):
        with Image.open(path) as image:
            assert image.tobytes() == probe.stdout[index * frame_bytes:(index + 1) * frame_bytes]


def test_one_frame_take_still_supplies_six_samples(video, tmp_path):
    one = tmp_path / "one.mp4"
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-i", str(video),
                    "-frames:v", "1", str(one)], check=True, capture_output=True, timeout=30)
    samples = tj._sample_frames(one, tmp_path / "samples")
    assert len(samples) == 6
    assert len(set(samples)) == 1


def test_runner_garbage_and_timeout_fail_closed(tmp_path, monkeypatch):
    monkeypatch.setattr(tj, "make_strip", lambda take, destination, previous: destination)
    result = tj.judge_take(tmp_path / "take.mp4", {"shot_id": "S1"}, runner=lambda *_: "nonsense")
    assert result["overall"] == "NOT_RUN" and result["raw_head"] == "nonsense"

    def timeout(*_):
        raise subprocess.TimeoutExpired("fake", 300)
    result = tj.judge_take(tmp_path / "take.mp4", {}, runner=timeout)
    assert result["overall"] == "NOT_RUN"
    assert "TimeoutExpired" in result["rule"]


@pytest.mark.parametrize("with_previous", [False, True])
def test_strip_layout_and_injected_runner_without_ffmpeg(tmp_path, monkeypatch, review, with_previous):
    frames = []
    for i in range(7):
        path = tmp_path / f"frame{i}.png"
        Image.new("RGB", (320, 180), (30 * i, 10, 200)).save(path)
        frames.append(path)
    samples = []

    def sample(video, directory, *, last_only=False):
        samples.append(last_only)
        return frames[:1] if last_only else frames[1:]

    monkeypatch.setattr(tj, "_sample_frames", sample)
    if with_previous:
        review["notes"]["CONTINUITY"] = "Frame 0 and Frame 1: the light changes."

    def runner(prompt, images):
        assert len(images) == 1
        count = 7 if with_previous else 6
        with Image.open(images[0]) as strip:
            assert strip.width <= 1280
            tile = strip.width // count
            for i in range(count):
                source_index = i if with_previous else i + 1
                assert strip.getpixel((i * tile + tile // 2, 100)) == (30 * source_index, 10, 200)
                # Each tile has a visible frame-number label above its image.
                assert strip.crop((i * tile, 0, (i + 1) * tile, 24)).getbbox() is not None
        return reply(review)

    previous = tmp_path / "prev.mp4" if with_previous else None
    result = tj.judge_take(tmp_path / "take.mp4", {"shot_id": "S1"}, previous, runner=runner)
    assert result["overall"] == "RECOMMEND_ACCEPT"
    assert result["previous"] == (str(previous) if with_previous else None)
    assert samples == ([False, True] if with_previous else [False])


def test_missing_take_never_calls_runner(tmp_path):
    def forbidden(*_):
        pytest.fail("Cannot judge missing media")
    result = tj.judge_take(tmp_path / "missing.mp4", {}, runner=forbidden)
    assert result["overall"] == "NOT_RUN"


def test_codex_runner_contract_is_mocked(tmp_path, monkeypatch, review):
    executable = tmp_path / "codex.exe"
    executable.touch()
    strip = tmp_path / "strip.png"
    calls = []

    def fake_run(argv, **kwargs):
        calls.append((argv, kwargs))
        if argv[0] == "powershell.exe":
            return SimpleNamespace(stdout=str(executable) + "\n")
        assert argv == [str(executable), "exec", "--skip-git-repo-check", "-s", "read-only", "--color", "never",
                        "-i", str(strip), "-o", argv[-2], "-"]
        assert kwargs["input"] == "review this"
        assert kwargs["timeout"] == 300
        assert kwargs["check"] is True
        assert Path(kwargs["cwd"]) == Path(argv[-2]).parent
        Path(argv[-2]).write_text(reply(review), encoding="utf-8")
        return SimpleNamespace(stdout="ignored")

    monkeypatch.setattr(tj.subprocess, "run", fake_run)
    assert _CODEX_RUNNER("review this", [strip]) == reply(review)
    assert "Get-AppxPackage -Name 'OpenAI.Codex*'" in calls[0][0][-1]
    assert "app/resources/codex.exe" in calls[0][0][-1]


def test_cli_writes_report_and_one_summary(tmp_path, monkeypatch, capsys, review):
    spec = tmp_path / "spec.json"
    spec.write_text('{"shot_id": "S1"}', encoding="utf-8")
    output = tmp_path / "judge.json"
    previous = tmp_path / "previous.mp4"
    take = tmp_path / "take.mp4"
    expected = {**tj.parse_reply(reply(review)), "shot_id": "S1"}

    def judge(t, s, p):
        assert (t, s, p) == (take, {"shot_id": "S1"}, previous)
        return copy.deepcopy(expected)

    monkeypatch.setattr(tj, "judge_take", judge)
    cli = runpy.run_path(str(ROOT / "tools" / "take_judge.py"))
    assert cli["main"](["--take", str(take), "--spec", str(spec), "--prev", str(previous), "--out", str(output)]) == 0
    assert json.loads(output.read_text(encoding="utf-8")) == expected
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 1 and "S1: RECOMMEND_ACCEPT (advisory)" in lines[0]


def test_cli_not_run_and_input_overwrite_guard(tmp_path, monkeypatch, capsys):
    spec = tmp_path / "spec.json"
    spec.write_text('{"shot_id": "S1"}', encoding="utf-8")
    output = tmp_path / "judge.json"
    monkeypatch.setattr(tj, "judge_take", lambda *_: {**tj._not_run("missing media"), "shot_id": "S1"})
    cli = runpy.run_path(str(ROOT / "tools" / "take_judge.py"))
    argv = ["--take", str(tmp_path / "missing.mp4"), "--spec", str(spec), "--out", str(output)]
    assert cli["main"](argv) == 1
    assert "NOT_RUN (advisory)" in capsys.readouterr().out
    with pytest.raises(SystemExit) as exc:
        cli["main"](argv[:-1] + [str(spec)])
    assert exc.value.code == 2
    assert spec.read_text(encoding="utf-8") == '{"shot_id": "S1"}'


def test_v2_prompt_carries_calibration_rules():
    prompt = tj.build_prompt({"shot_id": "S1", "listener": "OFFSCREEN_ANCHORED"}, has_previous=True)
    assert f'"take_judge_version": {tj.TAKE_JUDGE_VERSION}' in prompt
    for rule in ("OFFSCREEN", "Wider than spec", "burned into the frame", "separate face", "left/right swap",
                 "theatrical"):
        assert rule in prompt
