"""JPEG structure analysis: quantisation, block-grid alignment and ELA.

* Quantisation tables give the encoder quality and whether a standard
  (libjpeg/IJG) encoder or a device-specific one wrote the file.
* The 8x8 blocking grid of the last JPEG compression is always aligned to
  the image origin. A dominant grid at another phase means an earlier JPEG
  was cropped and re-saved; a grid inside a PNG/WebP reveals JPEG history.
* Error-level analysis (ELA) re-compresses the image and maps how much each
  region changes, normalised by local texture. Regions pasted from a
  differently compressed source stand out as compact outlier clusters.
"""

import io

import numpy as np
from PIL import Image
from scipy import ndimage

from .calibration import ELA_FRACTION, ELA_MIN_Z
from .evidence import Finding, ModuleResult

IJG_LUMA = np.array([
    16, 11, 10, 16, 24, 40, 51, 61, 12, 12, 14, 19, 26, 58, 60, 55,
    14, 13, 16, 24, 40, 57, 69, 56, 14, 17, 22, 29, 51, 87, 80, 62,
    18, 22, 37, 56, 68, 109, 103, 77, 24, 35, 55, 64, 81, 104, 113, 92,
    49, 64, 78, 87, 103, 121, 120, 101, 72, 92, 95, 98, 112, 100, 103, 99], np.float64)
IJG_CHROMA = np.full(64, 99.0)
IJG_CHROMA[[0, 1, 2, 3, 8, 9, 10, 11, 16, 17, 18, 24, 25]] = [17, 18, 24, 47, 18, 21, 26, 66, 24, 26, 56, 47, 66]

ELA_BLOCK = 16


def _ijg_table(base: np.ndarray, quality: int) -> np.ndarray:
    scale = 5000 / quality if quality < 50 else 200 - 2 * quality
    return np.clip(np.floor((base * scale + 50) / 100), 1, 255)


def estimate_quality(qtables: dict):
    """Return (quality 1-100, is_standard_ijg_table)."""
    luma = np.asarray(qtables.get(0, []), np.float64)
    if luma.size != 64:
        return None, False
    chroma = np.asarray(qtables.get(1, []), np.float64)
    best_q, best_err, exact = None, np.inf, False
    for q in range(1, 101):
        err = np.abs(_ijg_table(IJG_LUMA, q) - luma).sum()
        if chroma.size == 64:
            err += np.abs(_ijg_table(IJG_CHROMA, q) - chroma).sum()
        if err < best_err:
            best_q, best_err = q, err
    exact = best_err == 0
    if not exact:
        # Non-standard tables: derive an equivalent quality from mean step size.
        ratio = luma.mean() / IJG_LUMA.mean() * 100
        best_q = int(np.clip(round((200 - ratio) / 2 if ratio <= 100 else 5000 / ratio), 1, 100))
    return best_q, exact


def blocking_grid(gray: np.ndarray):
    """Blockiness strength and phase along x and y (phase 7 == aligned with origin)."""
    out = {}
    for axis, name in ((1, "x"), (0, "y")):
        d = np.abs(np.diff(gray, axis=axis))
        prof = d.mean(axis=1 - axis)
        n = len(prof) // 8 * 8
        folded = prof[:n].reshape(-1, 8).mean(axis=0)
        phase = int(np.argmax(folded))
        others = np.delete(folded, phase)
        strength = float(folded[phase] / (np.median(others) + 1e-6) - 1)
        second = int(np.argsort(folded)[-2])
        second_strength = float(folded[second] / (np.median(np.delete(folded, [phase, second])) + 1e-6) - 1)
        out[name] = (strength, phase, second_strength, second)
    return out


def _ela(img, quality: int):
    # The analysis crop keeps native pixels and the 8x8 grid phase.
    arr = np.clip(img.rgb, 0, 255).astype(np.uint8)
    pil = Image.fromarray(arr)
    buf = io.BytesIO()
    pil.save(buf, "JPEG", quality=int(np.clip(quality, 60, 95)))
    re = np.asarray(Image.open(io.BytesIO(buf.getvalue())).convert("RGB"), dtype=np.float32)
    a = arr.astype(np.float32)
    diff = np.abs(a - re).mean(axis=2)
    gray = a.mean(axis=2)
    texture = np.abs(gray - ndimage.uniform_filter(gray, 3))
    clipped = ((a >= 254.5) | (a <= 0.5)).any(axis=2)

    b = ELA_BLOCK
    h, w = diff.shape[0] // b * b, diff.shape[1] // b * b
    def blocks(x):
        return x[:h, :w].reshape(h // b, b, w // b, b).mean(axis=(1, 3))
    return blocks(diff), blocks(texture), blocks(clipped.astype(np.float32))


def _ela_regions(E, T, C):
    valid = (C < 0.05) & (T > 0.3)
    if valid.sum() < 64:
        return None
    x, y = np.log(T[valid] + 0.1), np.log(E[valid] + 0.1)
    coef = np.polyfit(x, y, 1)
    resid = y - np.polyval(coef, x)
    keep = np.abs(resid - np.median(resid)) < 2.5 * (np.median(np.abs(resid - np.median(resid))) * 1.4826 + 1e-6)
    coef = np.polyfit(x[keep], y[keep], 1)
    R = np.zeros_like(E)
    R[valid] = np.log(E[valid] + 0.1) - np.polyval(coef, np.log(T[valid] + 0.1))
    # Floor the spread: re-saving at the file's own quality can make most blocks
    # change by almost nothing, which would turn trivial differences into huge z.
    mad = max(np.median(np.abs(R[valid] - np.median(R[valid]))) * 1.4826, 0.25)
    Z = np.where(valid, (R - np.median(R[valid])) / mad, 0.0)
    Zs = ndimage.uniform_filter(Z, 3)  # regional averaging suppresses isolated texture outliers

    best = None
    for sign in (1, -1):
        mask = valid & (sign * Zs > 1.6)
        mask = ndimage.binary_opening(mask, structure=np.ones((2, 2)))
        labels, n = ndimage.label(mask)
        if n == 0:
            continue
        sizes = ndimage.sum(mask, labels, np.arange(1, n + 1))
        k = int(np.argmax(sizes)) + 1
        frac = float(sizes[k - 1] / valid.sum())
        mean_z = float(sign * Z[labels == k].mean())
        cand = (frac, mean_z, sign)
        if best is None or frac * mean_z > best[0] * best[1]:
            best = cand
    return best


def analyze(img) -> ModuleResult:
    res = ModuleResult("jpeg")
    meas = res.measurements
    grid = blocking_grid(img.gray)
    gx, gy = grid["x"], grid["y"]
    meas.update(block_grid_strength_x=gx[0], block_grid_strength_y=gy[0],
                block_grid_phase=[gx[1], gy[1]], secondary_grid_strength=[gx[2], gy[2]])
    strong_grid = gx[0] > 0.12 and gy[0] > 0.12
    aligned = gx[1] == 7 and gy[1] == 7

    if img.is_jpeg:
        q, standard = estimate_quality(getattr(img.pil, "quantization", {}) or {})
        meas.update(jpeg_quality=q, standard_ijg_tables=standard)
        try:
            from PIL import JpegImagePlugin
            meas["chroma_subsampling"] = {0: "4:4:4", 1: "4:2:2", 2: "4:2:0"}.get(
                JpegImagePlugin.get_sampling(img.pil), "other")
        except Exception:
            pass
        meas["progressive"] = bool(img.pil.info.get("progressive") or img.pil.info.get("progression"))

        if strong_grid and not aligned:
            res.add(Finding("misaligned_grid", "Misaligned Compression Grid",
                            f"The dominant 8x8 JPEG grid sits at offset ({(gx[1] + 1) % 8}, {(gy[1] + 1) % 8}) "
                            "instead of the origin: an earlier JPEG was cropped and re-saved.", manip=0.8))
        elif aligned and gx[2] > 0.25 and gy[2] > 0.25 and gx[3] != 7 and gy[3] != 7:
            res.add(Finding("double_grid", "Double JPEG Compression",
                            "A second, shifted 8x8 compression grid is visible beneath the current one, "
                            "showing the image was cropped from another JPEG and recompressed.", manip=0.6))

        if q is not None:
            E, T, C = _ela(img, q)
            region = _ela_regions(E, T, C)
            if region:
                frac, mean_z, sign = region
                meas.update(ela_region_fraction=frac, ela_region_z=mean_z * sign)
                if ELA_FRACTION[0] <= frac <= ELA_FRACTION[1] and mean_z > ELA_MIN_Z:
                    weight = min(2.0, 0.8 + 0.25 * (mean_z - ELA_MIN_Z))
                    kind = "higher" if sign > 0 else "lower"
                    res.add(Finding("ela_region", "Localised Compression Inconsistency",
                                    f"Error-level analysis isolates a compact region ({frac:.0%} of the image) with "
                                    f"markedly {kind} recompression error than surrounding content of similar "
                                    "texture, consistent with pasted or retouched content.", manip=weight))
    else:
        res.note = f"{img.format} container; JPEG-specific checks limited to grid history"
        if strong_grid:
            res.add(Finding("jpeg_history", "Hidden JPEG History",
                            f"This {img.format} file carries an 8x8 JPEG blocking grid: it was converted from a "
                            "JPEG, so its pixels have been re-encoded at least once."
                            + ("" if aligned else " The grid is shifted, so it was also cropped."),
                            manip=0.0 if aligned else 0.5))
    return res
