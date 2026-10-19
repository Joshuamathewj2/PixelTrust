"""Usage: python tools/run_benchmark.py DATA_DIR OUT.jsonl [conditions]

DATA_DIR holds real/ and ai/ subfolders. Each image is analysed as-is and under
degradations (cropped PNG, social 1080px JPEG q85, 0.75x reshared JPEG q85).
"""
import glob
import io
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from PIL import Image  # noqa: E402

from forensics import ForensicEngine  # noqa: E402
from forensics.image_io import load_image  # noqa: E402

data_root, out_path = (sys.argv + ["", ""])[1:3]
conditions = sys.argv[3].split(",") if len(sys.argv) > 3 else ["original", "cropped", "social", "reshared"]
eng = ForensicEngine()


def variant(raw, cond):
    if cond == "original":
        return raw
    im = Image.open(io.BytesIO(raw))
    im.load()
    im = im.convert("RGB")
    buf = io.BytesIO()
    if cond == "stripped":
        im.save(buf, "PNG")
    elif cond == "social":
        s = 1080 / max(im.size)
        if s < 1:
            im = im.resize((round(im.width * s), round(im.height * s)), Image.LANCZOS)
        im.save(buf, "JPEG", quality=85)
    elif cond == "jpeg90":
        im.save(buf, "JPEG", quality=90)
    elif cond == "cropped":
        dx, dy = int(im.width * 0.07) // 2 * 2, int(im.height * 0.07) // 2 * 2
        im.crop((dx, dy, im.width - dx, im.height - dy)).save(buf, "PNG")
    elif cond == "reshared":
        im = im.resize((round(im.width * 0.75), round(im.height * 0.75)), Image.LANCZOS)
        im.save(buf, "JPEG", quality=85)
    return buf.getvalue()



def work(args):
    label, f = args
    raw = open(f, "rb").read()
    out = []
    for cond in conditions:
        try:
            r = eng.process(variant(raw, cond))
        except Exception as e:
            out.append(json.dumps({"file": os.path.basename(f), "label": label, "cond": cond, "error": str(e)}))
            continue
        feats = {}
        for mname, m in r["modules"].items():
            for k, v in m["measurements"].items():
                if isinstance(v, (int, float, bool, str)) or v is None:
                    feats[f"{mname}.{k}"] = v
        out.append(json.dumps(dict(file=os.path.basename(f), label=label, cond=cond, score=r["score"],
                         cls=r["classification"], p_ai=r["ai_probability"], p_m=r["manipulation_probability"],
                         findings=[e["key"] for e in r["evidence"]], feats=feats, ms=r["processing_ms"],
                         fmt=r["image"]["format"], w=r["image"]["width"], h=r["image"]["height"])))
    return out


if __name__ == "__main__":
    import multiprocessing as mp
    jobs = [(label, f) for label in ("real", "ai") for f in sorted(glob.glob(os.path.join(data_root, label, "*")))
            if "utm_" not in f]
    done = set()
    if os.path.exists(out_path):
        for line in open(out_path):
            done.add(json.loads(line)["file"])
    jobs = [j for j in jobs if os.path.basename(j[1]) not in done]
    with mp.Pool(6) as pool, open(out_path, "a") as fh:
        for i, lines in enumerate(pool.imap_unordered(work, jobs)):
            fh.write(chr(10).join(lines) + chr(10))
            fh.flush()
            if i % 25 == 0:
                print(i, len(jobs), flush=True)
    print("CALIB DONE", flush=True)
