"""Usage: python tools/fetch_dataset.py DATA_DIR TREE.json

TREE.json is the GitHub tree listing of drewnoakes/metadata-extractor-images:
  curl -s "https://api.github.com/repos/drewnoakes/metadata-extractor-images/git/trees/main?recursive=1" > tree.json
Requires pyarrow (calibration only, not a server dependency).
"""
import io
import json
import os
import random
import sys
import time
import urllib.parse
import urllib.request

import pyarrow.parquet as pq

out = sys.argv[1]
tree_path = sys.argv[2]
UA = {"User-Agent": "PixelTrustCalibration/1.0 (https://pixel-trust.vercel.app)"}
random.seed(1)


def get(url, rng=None, tries=4):
    for a in range(tries):
        try:
            h = dict(UA)
            if rng:
                h["Range"] = f"bytes={rng[0]}-{rng[1]}"
            return urllib.request.urlopen(urllib.request.Request(url, headers=h), timeout=120).read()
        except Exception as e:
            print("  retry", a, url[-60:], e, flush=True)
            time.sleep(5 * (a + 1))
    return None


def save(label, name, data):
    d = os.path.join(out, label)
    os.makedirs(d, exist_ok=True)
    p = os.path.join(d, name)
    if data and not os.path.exists(p):
        open(p, "wb").write(data)


class HttpFile(io.RawIOBase):
    """Seekable read-only HTTP file (range requests) so pyarrow reads only what it needs."""
    def __init__(self, url):
        self.url, self.pos = url, 0
        req = urllib.request.Request(url, headers=UA, method="HEAD")
        self.size = int(urllib.request.urlopen(req, timeout=60).headers["Content-Length"])

    def seekable(self): return True
    def readable(self): return True
    def tell(self): return self.pos

    def seek(self, off, whence=0):
        self.pos = off if whence == 0 else (self.pos + off if whence == 1 else self.size + off)
        return self.pos

    def readinto(self, b):
        n = min(len(b), self.size - self.pos)
        if n <= 0:
            return 0
        data = get(self.url, (self.pos, self.pos + n - 1))
        b[:len(data)] = data
        self.pos += len(data)
        return len(data)


def parquet_images(repo, path, n, prefix):
    url = f"https://huggingface.co/datasets/{repo}/resolve/main/{path}"
    try:
        pf = pq.ParquetFile(io.BufferedReader(HttpFile(url), buffer_size=4 << 20))
        tbl = pf.read_row_group(0)
    except Exception as e:
        print("parquet fail", repo, e, flush=True)
        return
    cols = tbl.column_names
    col = next((c for c in cols if c.lower() in ("image", "img", "jpg", "png")), None)
    print(repo, "cols", cols, "rows", tbl.num_rows, flush=True)
    if col is None:
        return
    vals = tbl.column(col).to_pylist()
    for i, v in enumerate(vals[:n]):
        data = v.get("bytes") if isinstance(v, dict) else v
        if not data:
            continue
        ext = ".png" if data[:4] == b"\x89PNG" else (".jpg" if data[:2] == b"\xff\xd8" else ".webp" if data[8:12] == b"WEBP" else ".bin")
        save("ai", f"{prefix}_{i:03d}{ext}", data)
    print("  saved", min(n, len(vals)), prefix, flush=True)


# ---- real: camera originals from the metadata-extractor test corpus --------------
tree = json.load(open(tree_path))["tree"]
cams = [x for x in tree if x["path"].lower().endswith((".jpg", ".jpeg")) and x.get("size", 0) > 1200000
        and "/" in x["path"] and x["path"].split("/")[0] == "jpg"]
random.shuffle(cams)
picked = cams[:90]
for i, x in enumerate(picked):
    url = "https://raw.githubusercontent.com/drewnoakes/metadata-extractor-images/main/" + urllib.parse.quote(x["path"])
    name = "cam_" + os.path.basename(x["path"]).replace(" ", "_")
    if not os.path.exists(os.path.join(out, "real", name)):
        save("real", name, get(url))
print("real done", len(picked), flush=True)

# ---- ai: individual-file repos ------------------------------------------------------
def repo_files(repo, prefix_dir=""):
    d = json.loads(get(f"https://huggingface.co/api/datasets/{repo}/tree/main/{prefix_dir}".rstrip("/")))
    return [x["path"] for x in d if x["type"] == "file" and x["path"].lower().endswith((".jpg", ".jpeg", ".png", ".webp"))]


for repo, sub, n, prefix in [("ehristoforu/dalle-3-images", "images", 30, "dalle3tg"),
                             ("bitmind/stable-diffusion-xl___individual-files", "", 20, "sdxl"),
                             ("bitmind/realvis-xl___individual-files", "", 20, "realvisxl"),
                             ("parrotzone/sdxl-1.0", "grids", 10, "sdxlgrid")]:
    files = [f for f in repo_files(repo, sub) if "_thumb" not in f and "checkpoint" not in f]
    random.shuffle(files)
    for i, f in enumerate(files[:n]):
        save("ai", f"{prefix}_{i:03d}{os.path.splitext(f)[1].lower()}",
             get(f"https://huggingface.co/datasets/{repo}/resolve/main/{urllib.parse.quote(f)}"))
    print("saved", prefix, flush=True)

# ---- ai: parquet sets (original generator output bytes) -------------------------------
for repo, path, n, prefix in [
        ("bitmind/GenImage_MidJourney", "data/train-00000-of-00402.parquet", 30, "mj5"),
        ("bitmind/bm-subnet-FLUX.1-dev", "data/2024_10_13_weekly-00000-of-00001.parquet", 30, "flux"),
        ("OpenDatasets/dalle-3-dataset", "data/train-00000-of-00067.parquet", 30, "dalle3"),
        ("bitmind/GenImage_ADM", None, 15, "adm"),
        ("bitmind/GenImage_BigGAN", None, 15, "biggan"),
        ("bitmind/GenImage_glide", None, 15, "glide"),
        ("bitmind/GenImage_wukong", None, 15, "wukong"),
        ("bitmind/GenImage_VQDM", None, 15, "vqdm")]:
    if path is None:
        d = json.loads(get(f"https://huggingface.co/api/datasets/{repo}/tree/main/data"))
        path = sorted(x["path"] for x in d if x["path"].endswith(".parquet"))[0]
    parquet_images(repo, path, n, prefix)
print("ALL DONE", flush=True)
