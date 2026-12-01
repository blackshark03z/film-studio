"""WP LANE_STABILITY_SHIP1 S4 (D1): ``afp-film lane bootstrap``.

tmp dirs only; the Muse CLI is an injected fake (no real plan / compile, no network, nothing sent). The fake mirrors the
two real contracts bootstrap depends on: ``lane-design plan`` records one ``KF_<first shot of a keyframe_key>`` plate item
per key in design_stills.json, and ``compile`` binds ``first_frame_path`` from keyframes_index.json (shot id first, then
keyframe_key, else the anchor: screenplay_compiler.py:1909-1927).
"""
from __future__ import annotations

import json
from pathlib import Path

from film_pipeline import cli as C

ANCHOR = "assets/anchors/a.png"


class FakeMuse:
    def __init__(self, muse: Path, plan_rc: int = 0, compile_rc: int = 0) -> None:
        self.muse, self.plan_rc, self.compile_rc = muse, plan_rc, compile_rc
        self.calls: list[list[str]] = []

    def __call__(self, argv):
        argv = list(argv)
        self.calls.append(argv)
        if argv[3] == "lane-design" and argv[5] == "plan":
            if self.plan_rc:
                return self.plan_rc, json.dumps({"ok": False, "code": "KF_STAGING_BLOCKED", "reason": "axis"})
            write_design(self.muse)
            return 0, json.dumps({"ok": True, "planned": ["KF_S1"], "items_total": 2})
        if argv[3] == "compile":
            if self.compile_rc:
                return self.compile_rc, "[!] HARD stale"
            index_p = self.muse / "assets" / "keyframes" / "keyframes_index.json"
            index = json.loads(index_p.read_text(encoding="utf-8")) if index_p.is_file() else {}
            man = json.loads((self.muse / "shots_manifest.json").read_text(encoding="utf-8"))
            for s in man["shots"]:
                s["first_frame_path"] = index.get(s["shot_id"]) or index.get(s.get("keyframe_key")) or ANCHOR
            (self.muse / "shots_manifest.json").write_text(json.dumps(man, indent=2), encoding="utf-8")
            return 0, "[+] compiled"
        raise AssertionError(argv)


SHOTS = [{"shot_id": "S1", "keyframe_key": "K1"}, {"shot_id": "S2", "keyframe_key": "K1"},
         {"shot_id": "S3", "keyframe_key": "K2"}, {"shot_id": "S4"}]   # S4: a prop insert, no scene keyframe


def write_design(muse: Path) -> None:
    firsts: dict[str, str] = {}
    for s in SHOTS:
        if s.get("keyframe_key"):
            firsts.setdefault(s["keyframe_key"], s["shot_id"])
    items = [{"shot_id": f"KF_{sid}", "design_kind": "plate", "kf_id": key, "compiled_prompt": "p",
              "aspect_ratio": "16:9", "extra_refs": [], "design_target": f"assets/setups/KF_{sid}.png"}
             for key, sid in firsts.items()]
    items.append({"shot_id": "CHAR_A", "design_kind": "anchor", "kf_id": "CHAR_A", "compiled_prompt": "p",
                  "aspect_ratio": "1:1", "extra_refs": [], "design_target": "assets/anchors/CHAR_A.png"})
    (muse / "design_stills.json").write_text(
        json.dumps({"version": 1, "items": sorted(items, key=lambda i: i["shot_id"])}, indent=2, sort_keys=True) + "\n",
        encoding="utf-8")


def make_film(tmp: Path, finish_args=None):
    muse = tmp / "muse" / "farm"
    muse.mkdir(parents=True)
    (muse / "story_bible.json").write_text(json.dumps({"project_title": "Farm", "characters": [], "locations": []}),
                                           encoding="utf-8")
    (muse / "shots_manifest.json").write_text(json.dumps({"shots": [dict(s, first_frame_path="") for s in SHOTS]}),
                                              encoding="utf-8")
    if finish_args is not None:
        (muse / "preprod_report.json").write_text(json.dumps({"finish_args": finish_args}), encoding="utf-8")
    template = tmp / "template.json"
    template.write_text(json.dumps({"film_root": "OTHER", "muse_film": "OTHER", "muse_tag": "tag", "python": "py",
                                    "accounts": ["A", "B"], "max_sends": 40, "wave_size": 3}), encoding="utf-8")
    return muse, tmp / "films", template


def run(muse, root, template, fake, **kw):
    return C.lane_bootstrap(muse, cap="40", root=root, from_spec=template, muse_cmd=fake, **kw)


def snapshot(tmp: Path) -> dict:
    return {str(p.relative_to(tmp)): p.read_bytes() for p in sorted(tmp.rglob("*")) if p.is_file()}


def index_of(muse: Path) -> dict:
    return json.loads((muse / "assets" / "keyframes" / "keyframes_index.json").read_text(encoding="utf-8"))


def target(muse: Path, sid: str) -> str:
    return str(muse.resolve() / "assets" / "setups" / f"KF_{sid}.png")


def test_fresh_film_gets_index_compile_flags_and_spec(tmp_path):
    muse, root, template = make_film(tmp_path, {"audio_mode": "hybrid_narrated", "cinematic_cutaways": True})
    fake = FakeMuse(muse)
    out, code = run(muse, root, template, fake)
    assert code == 0 and out["ok"] and out["code"] == "OK", out
    assert index_of(muse) == {"S1": target(muse, "S1"), "S2": target(muse, "S1"), "S3": target(muse, "S3")}
    assert [c[3] for c in fake.calls] == ["lane-design", "compile"] and fake.calls[0][-1] == "plan"
    comp = fake.calls[1]
    assert comp[comp.index("--audio-mode") + 1] == "hybrid_narrated" and "--cinematic-cutaways" in comp
    spec = json.loads(Path(out["spec_path"]).read_text(encoding="utf-8"))
    assert Path(out["spec_path"]) == (root / "farm" / "_autopilot" / "spec_bootstrap.json").resolve()
    assert spec["video"] == ["S1", "S2", "S3", "S4"] and spec["stills"] == ["CHAR_A", "KF_S1", "KF_S3"]
    assert spec["needs"] == {"S1": ["KF_S1"], "S2": ["KF_S1"], "S3": ["KF_S3"]}
    assert spec["accounts"] == ["A", "B"] and spec["max_sends"] == 40 and spec["wave_size"] == 3 and spec["muse_tag"] == "tag"
    assert spec["film_root"] == str((root / "farm").resolve()) and spec["muse_film"] == str(muse.resolve())   # not the template's
    assert (root / "farm" / "film.json").is_file()


def test_missing_report_compiles_with_defaults(tmp_path):
    muse, root, template = make_film(tmp_path)
    fake = FakeMuse(muse)
    out, code = run(muse, root, template, fake)
    comp = fake.calls[1]
    assert code == 0 and out["finish_args_source"] == "defaults"
    assert comp[comp.index("--audio-mode") + 1] == "native_drama" and "--cinematic-cutaways" not in comp


def test_existing_bindings_are_kept_and_only_missing_shots_are_added(tmp_path):
    muse, root, template = make_film(tmp_path)
    kf = muse / "assets" / "keyframes"
    kf.mkdir(parents=True)
    # S2 is bound by shot id to the right still; K2 (S3's keyframe_key) is bound too -> S3 needs no shot-id entry
    existing = {"S2": target(muse, "S1"), "K2": target(muse, "S3")}
    (kf / "keyframes_index.json").write_text(json.dumps(existing), encoding="utf-8")
    out, code = run(muse, root, template, FakeMuse(muse))
    assert code == 0, out
    assert index_of(muse) == {**existing, "S1": target(muse, "S1")} and out["index_added"] == ["S1"]
    assert list(index_of(muse))[:2] == ["S2", "K2"]


def test_a_stale_existing_binding_fails_first_frame_unbound_and_writes_no_spec(tmp_path):
    muse, root, template = make_film(tmp_path)
    kf = muse / "assets" / "keyframes"
    kf.mkdir(parents=True)
    stale = str(muse / "assets" / "keyframes" / "old_wrong.png")
    (kf / "keyframes_index.json").write_text(json.dumps({"S1": stale}), encoding="utf-8")
    out, code = run(muse, root, template, FakeMuse(muse))
    assert code == 3 and not out["ok"] and out["step"] == "verify" and out["code"] == "FIRST_FRAME_UNBOUND"
    assert out["shots"] == ["S1"]
    assert index_of(muse)["S1"] == stale   # never overwritten
    assert not (root / "farm" / "_autopilot").exists()


def test_dry_run_writes_and_runs_nothing(tmp_path):
    muse, root, template = make_film(tmp_path, {"audio_mode": "native_drama"})
    write_design(muse)   # an earlier plan: the dry run reads it
    before, fake = snapshot(tmp_path), FakeMuse(muse)
    out, code = run(muse, root, template, fake, dry_run=True)
    assert code == 0 and out["ok"] and out["dry_run"] and fake.calls == []
    assert out["index_would_add"] == {"S1": target(muse, "S1"), "S2": target(muse, "S1"), "S3": target(muse, "S3")}
    assert snapshot(tmp_path) == before and not root.exists()


def test_second_run_changes_no_file(tmp_path):
    muse, root, template = make_film(tmp_path, {"audio_mode": "native_drama"})
    first, c1 = run(muse, root, template, FakeMuse(muse))
    assert c1 == 0 and first["spec_written"] and first["index_added"]
    spec_p, index_p = Path(first["spec_path"]), muse / "assets" / "keyframes" / "keyframes_index.json"
    before, mtimes = snapshot(tmp_path), (spec_p.stat().st_mtime_ns, index_p.stat().st_mtime_ns)
    second, c2 = run(muse, root, template, FakeMuse(muse))
    assert c2 == 0 and second["ok"] and second["index_added"] == [] and second["spec_written"] is False
    assert snapshot(tmp_path) == before
    assert (spec_p.stat().st_mtime_ns, index_p.stat().st_mtime_ns) == mtimes


def test_a_failing_step_stops_the_chain(tmp_path):
    muse, root, template = make_film(tmp_path)
    fake = FakeMuse(muse, plan_rc=1)
    out, code = run(muse, root, template, fake)
    assert code == 3 and (out["step"], out["code"]) == ("plan", "KF_STAGING_BLOCKED")
    assert [c[3] for c in fake.calls] == ["lane-design"] and not (muse / "assets" / "keyframes").exists()
    muse2, root2, template2 = make_film(tmp_path / "b")
    fake2 = FakeMuse(muse2, compile_rc=6)
    out2, code2 = run(muse2, root2, template2, fake2)
    assert code2 == 3 and (out2["step"], out2["code"]) == ("compile", "COMPILE_FAILED") and out2["rc"] == 6
    assert not (root2 / "farm" / "_autopilot").exists()


def test_onboard_failure_stops_before_any_muse_command(tmp_path):
    muse, root, template = make_film(tmp_path)
    (muse / "story_bible.json").write_text("not json", encoding="utf-8")
    fake = FakeMuse(muse)
    out, code = run(muse, root, template, fake)
    assert code == 3 and out["step"] == "onboard" and out["code"] == "MUSE_PROJECT_INVALID" and fake.calls == []


def test_a_missing_or_unusable_template_is_usage_and_runs_nothing(tmp_path):
    muse, root, template = make_film(tmp_path)
    fake = FakeMuse(muse)
    out, code = C.lane_bootstrap(muse, cap="40", root=root, muse_cmd=fake)
    assert code == 2 and out["code"] == "USAGE" and "--from-spec" in out["reason"]
    template.write_text(json.dumps({"muse_tag": "tag"}), encoding="utf-8")   # no accounts / max_sends
    out, code = run(muse, root, template, fake)
    assert code == 2 and out["code"] == "USAGE" and fake.calls == [] and not root.exists()


def test_cli_verb_accepts_dry_run(tmp_path, capsys):
    muse, root, template = make_film(tmp_path)
    write_design(muse)
    code = C.main(["lane", "bootstrap", "--muse-film", str(muse), "--root", str(root), "--from-spec", str(template),
                   "--dry-run"])
    out = json.loads(capsys.readouterr().out)
    assert code == 0 and out["ok"] and out["dry_run"] and not root.exists()
    code = C.main(["lane", "onboard", "--muse-film", str(muse), "--root", str(root), "--cap", "1", "--dry-run"])
    assert code == 2 and "--dry-run" in json.loads(capsys.readouterr().out)["reason"]


def test_a_binding_the_plan_rewrites_is_restored_before_the_compile(tmp_path):
    # Codex r2 #4: the index is snapshotted before lane-design plan; a pre-existing binding the plan moved is put back.
    muse, root, template = make_film(tmp_path)
    kf = muse / "assets" / "keyframes"
    kf.mkdir(parents=True)
    existing = {"S2": target(muse, "S1")}
    (kf / "keyframes_index.json").write_text(json.dumps(existing), encoding="utf-8")
    fake = FakeMuse(muse)
    plain = fake.__call__

    def plan_moves_s2(argv):
        out = plain(argv)
        if argv[3] == "lane-design":
            (kf / "keyframes_index.json").write_text(json.dumps({"S2": str(kf / "moved.png")}), encoding="utf-8")
        return out
    out, code = run(muse, root, template, plan_moves_s2)
    assert code == 0 and out["index_restored"] == ["S2"], out
    assert index_of(muse)["S2"] == target(muse, "S1")


def test_a_kf_item_of_another_key_fails_needs_mismatch_and_writes_no_spec(tmp_path):
    # Codex r2 #5: KF_S1 exists but its kf_id is not S1's keyframe_key: derive_needs gave S1/S2 no needs and the spec
    # passed them as "no scene still".
    muse, root, template = make_film(tmp_path)
    fake = FakeMuse(muse)
    plain = fake.__call__

    def plan_wrong_key(argv):
        out = plain(argv)
        if argv[3] == "lane-design":
            p = muse / "design_stills.json"
            doc = json.loads(p.read_text(encoding="utf-8"))
            for it in doc["items"]:
                if it["shot_id"] == "KF_S1":
                    it["kf_id"] = "K9"
            p.write_text(json.dumps(doc), encoding="utf-8")
        return out
    out, code = run(muse, root, template, plan_wrong_key)
    assert code == 3 and out["code"] == "NEEDS_MISMATCH" and out["shots"] == ["S1", "S2"], out
    assert not (root / "farm" / "_autopilot").exists()
