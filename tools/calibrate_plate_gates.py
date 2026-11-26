"""Calibrate the blocking_v1 plate gates (read-only on every input folder).

Mirror gate:
  positives = the real agy reverse plate + a jittered hflip of every master
              plate found (crop 80-95 %, small shift, brightness/contrast/
              saturation jitter, blur) -- what a regenerated mirror looks like;
  negatives = master vs other-location masters, master vs detail plate, master
              vs jittered side crops of itself (legit tighter coverage).
KF-to-plate check:
  agy farmer KFs, own plate = the plate they were given, other = the
  alternative; ground truth from the contact sheet: every agy KF shows the
  master layout, so the 8 reverse-plate KFs are true mismatches.
  farmer25 KFs: own = location master, other = hflip(master); all are true
  matches (precision check on a large clean set).

Usage:  python tools/calibrate_plate_gates.py --out <json>
"""

from __future__ import annotations

import argparse
import glob
import json
import os
import random
import sys
from pathlib import Path

from PIL import Image, ImageEnhance, ImageFilter

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from muse_studio.core import plate_gate as pg  # noqa: E402

AGY = "E:/film-work/_wt_agy_3min/projects/farmer_agy_3min"
AGY_REV_KFS = {"S402", "S406", "S409", "S411", "S413", "S417", "S419", "S422"}
MASTER_DIRS = [
    "D:/FilmStudio/projects/farmer25/assets/setups",
    "D:/film-work/BLACK_PILOT_P0_20261120/assets/setups",
    "D:/film-work/BIKER_DEAD_ENGINE_20261120/assets/setups",
    AGY + "/assets/setups",
]


def jitter(im: Image.Image, rng: random.Random, *, flip: bool) -> Image.Image:
    im = im.convert("RGB")
    if flip:
        im = im.transpose(Image.FLIP_LEFT_RIGHT)
    w, h = im.size
    s = rng.uniform(0.80, 0.95)
    cw, ch = int(w * s), int(h * s)
    x0 = rng.randint(0, w - cw)
    y0 = rng.randint(0, h - ch)
    im = im.crop((x0, y0, x0 + cw, y0 + ch)).resize((w, h))
    im = ImageEnhance.Brightness(im).enhance(rng.uniform(0.8, 1.2))
    im = ImageEnhance.Contrast(im).enhance(rng.uniform(0.8, 1.2))
    im = ImageEnhance.Color(im).enhance(rng.uniform(0.7, 1.3))
    return im.filter(ImageFilter.GaussianBlur(rng.uniform(0, 1.5)))


def masters() -> list[str]:
    out = []
    for d in MASTER_DIRS:
        out += sorted(glob.glob(os.path.join(d, "*__master_plate.png")))
    return [os.path.normpath(p) for p in out]


def mirror_cal(rng: random.Random) -> dict:
    ms = masters()
    pos, neg = [], []
    rev = os.path.normpath(AGY + "/assets/setups/LOC_FARMYARD__reverse_plate.png")
    m_agy = os.path.normpath(AGY + "/assets/setups/LOC_FARMYARD__master_plate.png")
    det = os.path.normpath(AGY + "/assets/setups/LOC_FARMYARD__detail_plate.png")
    pos.append(("agy_real_reverse", pg.mirror_check(m_agy, rev)))
    neg.append(("agy_detail", pg.mirror_check(m_agy, det)))
    for m in ms:
        im = Image.open(m)
        pos.append((f"hflip:{Path(m).name}", pg.mirror_check(m, jitter(im, rng, flip=True))))
        w, h = im.size
        sd = rng.choice(["left", "right"])
        cw = int(w * 0.6)
        x0 = 0 if sd == "left" else w - cw
        ch = int(cw * h / w)
        crop = im.convert("RGB").crop((x0, (h - ch) // 2, x0 + cw, (h - ch) // 2 + ch)).resize((w, h))
        neg.append((f"side_{sd}:{Path(m).name}", pg.mirror_check(m, jitter(crop, rng, flip=False))))
        others = [o for o in ms if Path(o).name != Path(m).name]
        for o in rng.sample(others, min(3, len(others))):
            neg.append((f"other:{Path(m).name}~{Path(o).name}", pg.mirror_check(m, o)))
    tp = sum(1 for _, r in pos if not r["ok"])
    fn = len(pos) - tp
    fp = sum(1 for _, r in neg if not r["ok"])
    tn = len(neg) - fp
    fp_items = [(n, r) for n, r in neg if not r["ok"]]
    fn_items = [(n, r) for n, r in pos if r["ok"]]
    return {
        "thresholds": {"MIRROR_MIN": pg.MIRROR_MIN, "MIRROR_MARGIN": pg.MIRROR_MARGIN},
        "n_pos": len(pos), "n_neg": len(neg), "tp": tp, "fn": fn, "fp": fp, "tn": tn,
        "precision": round(tp / max(1, tp + fp), 3), "recall": round(tp / max(1, len(pos)), 3),
        "agy_real_reverse": pos[0][1], "agy_detail": neg[0][1],
        "pos_flip_min": min(r["flip"] for _, r in pos),
        "neg_flip_max": max(r["flip"] for _, r in neg),
        "neg_same_max": max(r["same"] for _, r in neg),
        "fp_items": fp_items[:10], "fn_items": fn_items[:10],
        "_pos": pos, "_neg": neg,
    }


def kf_cal() -> dict:
    rows = []
    s = AGY + "/assets/setups"
    am = json.loads(Path(AGY + "/shots_manifest.json").read_text(encoding="utf-8"))
    shot_framing = {x.get("shot_id"): x.get("framing", "") for x in (am["shots"] if isinstance(am, dict) else am)}
    m = s + "/LOC_FARMYARD__master_plate.png"
    r = s + "/LOC_FARMYARD__reverse_plate.png"
    for kf in sorted(glob.glob(s + "/KF_S4*.png")):
        sid = Path(kf).stem[3:7]
        if int(sid[1:]) > 423:
            continue
        given_rev = sid in AGY_REV_KFS
        own, other = (r, m) if given_rev else (m, r)
        fr = shot_framing.get(sid, "")
        res = pg.kf_plate_check(kf, own, other, framing=fr)
        rows.append({"kf": Path(kf).stem, "given": "reverse" if given_rev else "master", "framing": fr,
                     "truth": "mismatch" if given_rev else "match", **res})
    # farmer25: own = location master, other = hflip(master)
    f25 = Path("D:/FilmStudio/projects/farmer25")
    man = json.loads((f25 / "shots_manifest.json").read_text(encoding="utf-8"))
    shots = man["shots"] if isinstance(man, dict) else man
    seen = set()
    for sh in shots:
        fp = sh.get("first_frame_path") or ""
        loc = sh.get("location") or ""
        kfp = f25 / fp if fp and not os.path.isabs(fp) else Path(fp)
        mp = f25 / "assets/setups" / f"{loc}__master_plate.png"
        if not fp or not kfp.stem.startswith("KF_") or not kfp.is_file() or not mp.is_file() or str(kfp) in seen:
            continue
        seen.add(str(kfp))
        flipped = Image.open(mp).transpose(Image.FLIP_LEFT_RIGHT)
        res = pg.kf_plate_check(str(kfp), str(mp), flipped, framing=sh.get("framing", ""))
        rows.append({"kf": f"f25:{kfp.stem}", "given": "master", "truth": "match",
                     "framing": sh.get("framing", ""), **res})
    def stats(sub):
        flagged = [x for x in sub if x["verdict"] == "mismatch"]
        tp = sum(1 for x in flagged if x["truth"] == "mismatch")
        pos = sum(1 for x in sub if x["truth"] == "mismatch")
        decided = [x for x in sub if x["verdict"] != "unsure"]
        correct = sum(1 for x in decided if x["verdict"] == x["truth"])
        return {"n": len(sub), "flagged": len(flagged), "tp": tp, "fp": len(flagged) - tp, "positives": pos,
                "precision": round(tp / max(1, len(flagged)), 3), "recall": round(tp / max(1, pos), 3),
                "abstain": len(sub) - len(decided), "accuracy_decided": round(correct / max(1, len(decided)), 3)}
    agy = [x for x in rows if not x["kf"].startswith("f25:")]
    f = [x for x in rows if x["kf"].startswith("f25:")]
    return {"KF_MARGIN": pg.KF_MARGIN, "KF_MARGIN_MEDIUM": pg.KF_MARGIN_MEDIUM, "agy": stats(agy), "farmer25": stats(f), "all": stats(rows),
            "agy_rows": agy, "f25_rows": f}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--kf-only", action="store_true", help="skip the mirror calibration")
    a = ap.parse_args()
    rng = random.Random(a.seed)
    mc = {} if a.kf_only else mirror_cal(rng)
    kc = kf_cal()
    full = {"mirror": mc, "kf": kc}
    Path(a.out).write_text(json.dumps(full, indent=1, default=str), encoding="utf-8")
    brief = {k: v for k, v in mc.items() if not k.startswith("_") and k not in ("fp_items", "fn_items")}
    print("MIRROR", json.dumps(brief))
    print("KF agy", json.dumps(kc["agy"]))
    print("KF f25", json.dumps(kc["farmer25"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
