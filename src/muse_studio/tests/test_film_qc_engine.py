import os
import sys
import unittest
from pathlib import Path

# Add project root
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from core.film_qc_engine import FilmQCEngine
from core.video_processor import VideoProcessor

class TestFilmQCEngine(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = Path("D:/Muse/muse_studio/data/test_qc_temp")
        self.tmp_dir.mkdir(parents=True, exist_ok=True)

    def tearDown(self):
        import shutil
        if self.tmp_dir.exists():
            shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def test_preflight_valid(self):
        shot = {
            "id": "SH01",
            "order": 1,
            "prompt": "Captain Brianna standing poised in cockpit door in exactly 16:9 aspect ratio. Locked-off static tripod shot, no camera motion.",
            "reference_images": []
        }
        ok, errs = FilmQCEngine.validate_shot_preflight(shot)
        self.assertTrue(ok)
        self.assertEqual(len(errs), 0)

    def test_preflight_reject_missing_aspect_ratio(self):
        shot = {
            "id": "SH02",
            "order": 2,
            "prompt": "Flight attendant shouting without camera rules."
        }
        ok, errs = FilmQCEngine.validate_shot_preflight(shot)
        self.assertFalse(ok)
        self.assertTrue(any("MISSING_ASPECT_RATIO" in e for e in errs))

    def test_preflight_reject_hazardous_finger_action(self):
        shot = {
            "id": "SH03",
            "order": 3,
            "prompt": "Captain holding phone in exactly 16:9 aspect ratio. Locked-off static tripod shot. She uses her index finger to tap screen."
        }
        ok, errs = FilmQCEngine.validate_shot_preflight(shot)
        self.assertFalse(ok)
        self.assertTrue(any("HAZARDOUS_FINGER_ACTION" in e for e in errs))
        self.assertTrue(any("MISSING_HAND_ANATOMY_GUARD" in e for e in errs))

    def test_postflight_qc_reject_hand_mutation(self):
        test_clip = self.tmp_dir / "hand_clip.mp4"
        VideoProcessor.create_synthetic_test_clip(test_clip, duration_s=4.0, text="HAND")
        shot_spec = {
            "id": "SH_HAND",
            "prompt": "Captain holds phone with five fingers.",
            "has_hand_defect": True
        }
        res = FilmQCEngine.evaluate_generated_clip(test_clip, shot_spec, min_duration_s=3.0)
        self.assertEqual(res["verdict"], "REJECT")
        self.assertTrue(any("DEFECT_ANATOMICAL_HAND_MUTATION" in d for d in res["defects"]))

    def test_postflight_qc_on_valid_video(self):
        # Create a test video using VideoProcessor
        test_clip = self.tmp_dir / "valid_clip.mp4"
        VideoProcessor.create_synthetic_test_clip(test_clip, duration_s=4.0, text="QC TEST")
        self.assertTrue(test_clip.exists())

        shot_spec = {"id": "SH01"}
        res = FilmQCEngine.evaluate_generated_clip(test_clip, shot_spec, min_duration_s=3.0)
        
        # Test synthetic clip might be rejected if frozen or accepted if dynamic
        self.assertIn("verdict", res)
        self.assertIn(res["verdict"], ["PASS", "REJECT"])
        self.assertIn("metrics", res)

    def test_postflight_qc_rejects_missing_file(self):
        non_existent = self.tmp_dir / "ghost.mp4"
        res = FilmQCEngine.evaluate_generated_clip(non_existent, {"id": "SH_NONE"})
        self.assertEqual(res["verdict"], "REJECT")
        self.assertEqual(res["defect_code"], "PROBE_FAILED")

    def test_native_dialogue_qc_interface(self):
        # Kiểm tra tính tương thích của Gate 5 ASR
        test_clip = self.tmp_dir / "dialogue_clip.mp4"
        VideoProcessor.create_synthetic_test_clip(test_clip, duration_s=4.0, text="SPEECH")
        
        # Test gọi verify_native_dialogue
        res = FilmQCEngine.verify_native_dialogue(test_clip, expected_dialogue="Hello world")
        self.assertIn("passed", res)
        self.assertIn("wer", res)
        self.assertIn("pauses", res)


class TestAxisPreflightUsesScreenSide(unittest.TestCase):
    """The axis is the locked screen side (`axis_gaze`), never the free-text per-beat gaze wording."""

    @staticmethod
    def _shot(n, gaze, cid="CHAR_A", chapter="CH01"):
        return {
            "shot_id": f"S{n}", "order": n, "chapter_id": chapter, "location": "LOC_1",
            "primary_character_id": cid, "gaze": gaze,
            "compiled_prompt": "16:9 locked-off static tripod shot. Quiet beat, lips completely closed.",
        }

    @classmethod
    def _axis_errors(cls, shots, bible=None):
        _, findings = FilmQCEngine.validate_manifest_preflight({"shots": shots}, bible=bible)
        return [f for f in findings if "AXIS" in f["error"]]

    def test_gaze_wording_change_without_side_change_is_not_an_axis_error(self):
        shots = [
            self._shot(1, "looking screen-right"),
            self._shot(2, "looks down at his feet"),
            self._shot(3, "looks toward the crowd"),
            self._shot(4, "looking screen-right, eyes on the ledger"),
        ]
        self.assertEqual(self._axis_errors(shots), [])
        bible = {"characters": [{"id": "CHAR_A", "axis_gaze": "looking screen-right"}]}
        self.assertEqual(self._axis_errors(shots, bible=bible), [])

    def test_gaze_only_wording_pair_has_no_shot_level_axis_error(self):
        ok, errs = FilmQCEngine.validate_shot_preflight(
            self._shot(2, "looks toward the crowd"), prev_shot=self._shot(1, "looks down at his feet")
        )
        self.assertTrue(ok, errs)

    def test_real_side_flip_is_hard(self):
        shots = [self._shot(1, "looking screen-right"), self._shot(2, "looking screen-left")]
        errs = self._axis_errors(shots)
        self.assertTrue(any("AXIS_JUMP_180" in f["error"] for f in errs))
        self.assertTrue(any("SCENE_AXIS_VIOLATION" in f["error"] and f["severity"] == "HARD" for f in errs))

    def test_side_flip_after_wording_only_beat_is_still_hard(self):
        shots = [
            self._shot(1, "looking screen-right"),
            self._shot(2, "looks down at his feet"),
            self._shot(3, "looks screen-left toward the crowd"),
        ]
        errs = self._axis_errors(shots)
        self.assertTrue(any(f["shot_id"] == "S3" and "SCENE_AXIS_VIOLATION" in f["error"] for f in errs))

    def test_bible_axis_gaze_is_the_lock_even_when_first_beat_names_no_side(self):
        bible = {"characters": [{"id": "CHAR_A", "axis_gaze": "looking screen-right"}]}
        shots = [self._shot(1, "looks down at his feet"), self._shot(2, "looking screen-left")]
        errs = self._axis_errors(shots, bible=bible)
        self.assertTrue(any(f["shot_id"] == "S2" and "SCENE_AXIS_VIOLATION" in f["error"] for f in errs))

    def test_explicit_screen_side_field_wins_over_gaze_text(self):
        a = self._shot(1, "looks down at his feet")
        b = self._shot(2, "looks toward the crowd")
        a["screen_side"], b["screen_side"] = "right", "left"
        self.assertTrue(self._axis_errors([a, b]))
        b["screen_side"] = "right"
        self.assertEqual(self._axis_errors([a, b]), [])

    def test_other_character_or_chapter_may_use_the_other_side(self):
        shots = [
            self._shot(1, "looking screen-right", cid="CHAR_A"),
            self._shot(2, "looking screen-left", cid="CHAR_B"),
            self._shot(3, "looking screen-left", cid="CHAR_A", chapter="CH02"),
        ]
        self.assertEqual(self._axis_errors(shots), [])


if __name__ == "__main__":
    unittest.main()
