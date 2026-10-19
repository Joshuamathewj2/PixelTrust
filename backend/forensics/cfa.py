"""Colour-filter-array (Bayer demosaicing) trace detection.

A camera sensor measures one colour per photosite through a 2x2 Bayer mosaic
and interpolates the missing two. Interpolated samples are, by construction,
well predicted by their neighbours, so the linear-prediction error of each
channel becomes periodic on the 2x2 lattice with a very specific layout:

* green: two diagonal phases (a quincunx) are original, the other two are
  interpolated;
* red and blue: one phase each is original, located on opposite diagonals of
  the green-interpolated quincunx.

Generative models synthesise all three channels jointly and never produce
this structure, so a clean Bayer signature is strong evidence of a camera.
Its absence is weak evidence only: resizing, strong JPEG and some phone
pipelines erase it. Within an image that does show the pattern, regions that
have lost it are a classic sign of splicing or generative in-painting.
"""

import numpy as np
from scipy import ndimage

from .calibration import CFA_ABSENT_LLR, CFA_PARTIAL, CFA_PARTIAL_LLR, CFA_STRONG, CFA_STRONG_LLR
from .evidence import Finding, ModuleResult

PHASES = ((0, 0), (0, 1), (1, 0), (1, 1))
CELL = 16          # phase-samples per block side -> 32x32 pixel blocks
LOCAL_CELL = 32    # 64x64 pixel blocks for the localisation map


def _prediction_error(ch: np.ndarray, diagonal: bool) -> np.ndarray:
    """Error of predicting each pixel from its neighbours.

    Green uses the 4-neighbour cross; red/blue also use the diagonals
    (weights 2 for edge, 1 for corner neighbours) because their sparser
    lattice is interpolated from both.
    """
    p = np.pad(ch, 1, mode="reflect")
    cross = p[:-2, 1:-1] + p[2:, 1:-1] + p[1:-1, :-2] + p[1:-1, 2:]
    if not diagonal:
        return ch - cross / 4.0
    diag = p[:-2, :-2] + p[:-2, 2:] + p[2:, :-2] + p[2:, 2:]
    return ch - (2 * cross + diag) / 12.0


def _phase_energy(err: np.ndarray, cell: int) -> np.ndarray:
    """Mean |error| per 2x2 phase per block -> array (4, by, bx)."""
    h, w = err.shape
    by, bx = h // (2 * cell), w // (2 * cell)
    out = np.empty((4, by, bx), np.float32)
    for i, (py, px) in enumerate(PHASES):
        sub = np.abs(err[py:by * 2 * cell:2, px:bx * 2 * cell:2])
        out[i] = sub.reshape(by, cell, bx, cell).mean(axis=(1, 3))
    return out


def _valid_blocks(rgb: np.ndarray, cell: int) -> np.ndarray:
    """Exclude clipped or nearly black blocks where the mosaic is not observable."""
    h, w = rgb.shape[:2]
    s = 2 * cell
    by, bx = h // s, w // s
    v = rgb[:by * s, :bx * s]
    clipped = ((v >= 254.5) | (v <= 0.5)).any(axis=2).reshape(by, s, bx, s).mean(axis=(1, 3))
    mean = v.mean(axis=2).reshape(by, s, bx, s).mean(axis=(1, 3))
    return (clipped < 0.10) & (mean > 12) & (mean < 245)


def analyze(img) -> ModuleResult:
    res = ModuleResult("cfa")
    rgb = img.rgb
    h, w = rgb.shape[:2]
    h2, w2 = h - h % (2 * LOCAL_CELL), w - w % (2 * LOCAL_CELL)
    if h2 < 128 or w2 < 128:
        res.applicable = False
        res.note = "Image too small for demosaicing analysis"
        return res
    rgb = rgb[:h2, :w2]
    if img.mode in ("L", "LA", "P", "1", "I;16", "I"):
        res.applicable = False
        res.note = "Grayscale/palette image: no colour mosaic to analyse"
        return res

    errs = [_prediction_error(rgb[..., c], diagonal=(c != 1)) for c in range(3)]

    valid = _valid_blocks(rgb, CELL)
    if valid.mean() < 0.15:
        res.applicable = False
        res.note = "Too few unsaturated regions to measure demosaicing"
        return res

    energies = [_phase_energy(e, CELL) for e in errs]          # each (4, by, bx)
    norm = [e / (e.mean(axis=0, keepdims=True) + 1e-6) for e in energies]
    r, g, b = (n[:, valid] for n in norm)                      # (4, nblocks)

    # Green quincunx: phases {01,10} vs {00,11}.
    q = np.log((g[1] + g[2] + 1e-6) / (g[0] + g[3] + 1e-6))
    gq = float(np.median(q))
    consistency = float(np.mean(np.sign(q) == np.sign(gq))) if gq != 0 else 0.5
    # A Bayer quincunx keeps the two phases inside each pair equal.
    pair_asym = float(np.median(np.abs(np.log((g[0] + 1e-6) / (g[3] + 1e-6))))
                      + np.median(np.abs(np.log((g[1] + 1e-6) / (g[2] + 1e-6))))) / 2

    r_med, b_med = np.median(r, axis=1), np.median(b, axis=1)
    r_peak, b_peak = int(np.argmax(r_med)), int(np.argmax(b_med))
    r_contrast = float(np.log(r_med[r_peak] / (np.delete(r_med, r_peak).mean() + 1e-6)))
    b_contrast = float(np.log(b_med[b_peak] / (np.delete(b_med, b_peak).mean() + 1e-6)))
    # Phases where green is interpolated (lower error) must host the R and B originals.
    g_interp = {0, 3} if gq > 0 else {1, 2}
    rb_layout = (r_peak != b_peak and r_peak in g_interp and b_peak in g_interp
                 and r_contrast > 0.08 and b_contrast > 0.08)

    strength = abs(gq)
    meas = res.measurements
    meas.update(green_quincunx_contrast=gq, block_consistency=consistency, pair_asymmetry=pair_asym,
                red_phase=r_peak, blue_phase=b_peak, red_contrast=r_contrast, blue_contrast=b_contrast,
                bayer_layout=rb_layout, blocks_used=int(valid.sum()))

    # Without a mosaic the sign of each block's green contrast is a coin flip,
    # so agreement is scored as a binomial z against chance. JPEG chroma
    # subsampling erases the red/blue layout in most camera JPEGs, so the tiers
    # rest on the green quincunx; the full layout is reported but not required.
    n_blocks = int(valid.sum())
    z = (consistency - 0.5) * 2 * np.sqrt(n_blocks)
    meas["consistency_z"] = float(z)

    def tier(t):
        return consistency >= t[0] and strength >= t[1] and z >= t[2]

    strong, moderate = tier(CFA_STRONG), tier(CFA_PARTIAL)
    meas["bayer_signature"] = "strong" if strong else ("partial" if moderate else "absent")

    if strong:
        res.add(Finding("cfa_present", "Camera Demosaicing Traces",
                        f"A consistent Bayer colour-filter-array interpolation pattern is present in "
                        f"{consistency:.0%} of regions (green contrast {strength:.2f}"
                        + (", full RGGB layout" if rb_layout else "") + "). Physical camera sensors leave this "
                        "pattern; generative models do not.", ai=CFA_STRONG_LLR))
    elif moderate:
        res.add(Finding("cfa_partial", "Partial Demosaicing Traces",
                        f"A camera colour-filter-array pattern is detectable (green contrast {strength:.2f}, "
                        f"{consistency:.0%} of regions agree), consistent with a camera image that was "
                        "compressed after capture.", ai=CFA_PARTIAL_LLR))
    else:
        res.add(Finding("cfa_absent", "No Demosaicing Traces",
                        "No camera colour-filter-array pattern was found. This is expected for AI images but "
                        "also for resized or heavily compressed photos.", ai=CFA_ABSENT_LLR))

    if strong or moderate:
        _localise(res, errs, rgb, gq, strength)
    return res


def _localise(res: ModuleResult, errs, rgb, gq: float, strength: float):
    """Find compact regions that lost the mosaic while the rest of the image keeps it."""
    g = _phase_energy(errs[1], LOCAL_CELL)
    g = g / (g.mean(axis=0, keepdims=True) + 1e-6)
    q = np.log((g[1] + g[2] + 1e-6) / (g[0] + g[3] + 1e-6)) * np.sign(gq)
    valid = _valid_blocks(rgb, LOCAL_CELL)
    if valid.sum() < 24:
        return
    ref = float(np.median(q[valid]))
    # Interpolation error is what reveals the mosaic: in smooth or noise-reduced
    # areas it vanishes innocently, so only textured blocks may count as "lost".
    activity = np.abs(errs[1])
    s = 2 * LOCAL_CELL
    by, bx = q.shape
    act = activity[:by * s, :bx * s].reshape(by, s, bx, s).mean(axis=(1, 3))
    textured = act >= np.median(act[valid])
    lost = valid & textured & (q < 0.2 * ref)
    lost = ndimage.binary_opening(lost, structure=np.ones((2, 2)))
    labels, n = ndimage.label(lost)
    if n == 0:
        return
    sizes = ndimage.sum(lost, labels, index=np.arange(1, n + 1))
    total = valid.sum()
    biggest = float(sizes.max())
    frac = biggest / total
    res.measurements.update(cfa_lost_region_fraction=frac)
    if biggest >= 6 and 0.04 <= frac <= 0.4 and strength > 0.08:
        # The clearer the mosaic elsewhere, the less innocent its local absence.
        weight = (1.0 if frac < 0.25 else 0.6) + min(1.5, strength)
        res.add(Finding("cfa_region_loss", "Localised Loss of Camera Traces",
                        f"A contiguous region covering {frac:.0%} of the analysed area lacks the camera "
                        "demosaicing pattern present everywhere else, a typical trace of splicing or "
                        "AI in-painting.", manip=weight))
