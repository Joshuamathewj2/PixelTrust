"""Usage: python tools/fit_bins.py OUT.jsonl [tune|holdout]  -- binned log-likelihood ratios per feature."""
import json, sys, zlib, numpy as np
rows = [json.loads(l) for l in open(sys.argv[1])]
split = sys.argv[2] if len(sys.argv) > 2 else "tune"
def is_tune(f): return zlib.crc32(f.encode()) % 2 == 0
data = []
for r in rows:
    if "error" in r: continue
    if (split == "tune") != is_tune(r["file"]): continue
    f = dict(r["feats"]); f["spectral.p16odd"] = f.get("spectral.lattice16_odd_prominence")
    data.append((r["label"], f))
def binned(key, edges):
    out = []
    lo = -np.inf
    for hi in list(edges) + [np.inf]:
        a = sum(1 for l, f in data if l == "ai" and isinstance(f.get(key), (int, float)) and lo <= f[key] < hi)
        b = sum(1 for l, f in data if l == "real" and isinstance(f.get(key), (int, float)) and lo <= f[key] < hi)
        na = sum(1 for l, f in data if l == "ai" and isinstance(f.get(key), (int, float)))
        nb = sum(1 for l, f in data if l == "real" and isinstance(f.get(key), (int, float)))
        llr = np.log(((a + 1) / (na + 2)) / ((b + 1) / (nb + 2)))
        out.append((lo, hi, a, b, round(float(llr), 2)))
        lo = hi
    return out
specs = {
    "noise.flat_residual_kurtosis": [5, 8, 15, 40, 150],
    "noise.noise_inhomogeneity": [0.08, 0.12, 0.2, 0.3, 0.45],
    "spectral.hf_tail_deviation": [-2.0, -1.2, -0.6, 0.0, 0.6],
    "noise.sigma_flat": [0.15, 0.3, 0.5, 1.0, 2.0],
    "noise.channel_noise_correlation": [0.5, 0.7, 0.8, 0.9, 0.95],
    "noise.noise_texture_coupling": [0.2, 0.4, 0.6, 0.8],
    "spectral.p16odd": [0.5, 0.58, 0.65, 0.75, 0.9, 1.1],
    "spectral.spectral_slope": [-3.2, -2.9, -2.7, -2.5, -2.3, -2.1],
}
print("n", sum(l == "ai" for l, _ in data), "ai /", sum(l == "real" for l, _ in data), "real")
for k, e in specs.items():
    print(k)
    for lo, hi, a, b, llr in binned(k, e):
        print(f"   [{lo:7.2f},{hi:7.2f})  ai={a:3d} real={b:3d}  llr={llr:+.2f}")
