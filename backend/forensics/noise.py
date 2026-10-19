"""Sensor-noise analysis.

Physical sensors add photon shot noise and read noise to every pixel. The
noise level depends on brightness but is otherwise homogeneous across the
frame, and demosaicing couples it between colour channels. Diffusion models
produce "noise" as part of the content: smooth areas come out unnaturally
clean, and what residual there is varies with the content rather than with
brightness. Spliced regions inherit the noise of their source image.
"""

import numpy as np
from scipy import ndimage

from .evidence import Finding, ModuleResult

BLOCK = 32
SIGMA_SCALE = np.sqrt(np.pi / 2) / 6.0


def _immerkaer(x: np.ndarray) -> np.ndarray:
    """Immerkaer noise mask (separable second difference), edge-padded to input size."""
    d = x[:-2] - 2 * x[1:-1] + x[2:]
    d = d[:, :-2] - 2 * d[:, 1:-1] + d[:, 2:]
    return np.pad(d, 1, mode="edge")


def _blocks(x: np.ndarray, b: int = BLOCK) -> np.ndarray:
    h, w = x.shape[0] // b * b, x.shape[1] // b * b
    return x[:h, :w].reshape(h // b, b, w // b, b)


def block_stats(img):
    gray, rgb = img.gray, img.rgb
    lap = _immerkaer(gray)
    sigma = _blocks(np.abs(lap)).mean(axis=(1, 3)) * SIGMA_SCALE
    grad = np.hypot(ndimage.sobel(gray, 0), ndimage.sobel(gray, 1))
    texture = _blocks(grad).mean(axis=(1, 3))
    mean = _blocks(gray).mean(axis=(1, 3))
    clipped = _blocks(((rgb >= 254.5) | (rgb <= 0.5)).any(axis=2).astype(np.float32)).mean(axis=(1, 3))
    valid = (mean > 16) & (mean < 240) & (clipped < 0.01)
    return sigma, texture, mean, valid, lap


def analyze(img) -> ModuleResult:
    res = ModuleResult("noise")
    meas = res.measurements
    sigma, texture, mean, valid, lap_gray = block_stats(img)
    if valid.sum() < 16:
        res.applicable = False
        res.note = "Too few well-exposed regions for noise analysis"
        return res

    tex_valid = texture[valid]
    flat_thr = np.percentile(tex_valid, 25)
    flat = valid & (texture <= flat_thr)
    s_flat = sigma[flat]
    sigma_flat = float(np.median(s_flat))
    meas.update(sigma_flat=sigma_flat, flat_blocks=int(flat.sum()))

    # Noise homogeneity inside intensity bins (sensor noise depends on level only).
    bins = np.clip((mean[flat] / 256 * 6).astype(int), 0, 5)
    cvs, weights = [], []
    for k in range(6):
        s = s_flat[bins == k]
        if len(s) >= 6:
            med = np.median(s)
            cvs.append(np.median(np.abs(s - med)) * 1.4826 / (med + 0.05))
            weights.append(len(s))
    noise_cv = float(np.average(cvs, weights=weights)) if cvs else None
    meas["noise_inhomogeneity"] = noise_cv

    # Relationship between texture and noise estimate in flat-ish areas:
    # sensor noise is independent of scene content at small scales.
    mid = valid & (texture <= np.percentile(tex_valid, 60))
    if mid.sum() >= 16:
        tex_corr = float(np.corrcoef(np.log(texture[mid] + 0.1), np.log(sigma[mid] + 0.05))[0, 1])
    else:
        tex_corr = None
    meas["noise_texture_coupling"] = tex_corr

    # Cross-channel correlation of the high-pass residual in flat regions.
    chan_corr = None
    if img.mode not in ("L", "LA", "P", "1", "I;16", "I"):
        res_c = [_immerkaer(img.rgb[..., c]) for c in range(3)]
        fmask = np.kron(flat, np.ones((BLOCK, BLOCK), bool))
        hh, ww = fmask.shape
        r, g, b = (x[:hh, :ww][fmask] for x in res_c)
        if r.size > 4096:
            chan_corr = float((np.corrcoef(r, g)[0, 1] + np.corrcoef(b, g)[0, 1]) / 2)
    meas["channel_noise_correlation"] = chan_corr

    # Residual kurtosis in flat areas: sensor noise is close to Gaussian.
    fmask = np.kron(flat, np.ones((BLOCK, BLOCK), bool))
    lap = lap_gray[:fmask.shape[0], :fmask.shape[1]][fmask]
    if lap.size > 4096:
        m2 = np.mean((lap - lap.mean()) ** 2) + 1e-9
        kurt = float(np.mean((lap - lap.mean()) ** 4) / m2 ** 2)
    else:
        kurt = None
    meas["flat_residual_kurtosis"] = kurt

    _interpret(res, img, sigma_flat, noise_cv, tex_corr, chan_corr, kurt)
    _localise(res, sigma, texture, mean, valid, sigma_flat)
    return res


def _interpret(res, img, sigma_flat, noise_cv, tex_corr, chan_corr, kurt):
    from .calibration import lookup

    llr = lookup("sigma_flat", sigma_flat)
    if llr > 0:
        res.add(Finding("noise_clean", "Synthetic Noise Pattern: Overly Clean",
                        f"Smooth regions are almost noise-free (sigma {sigma_flat:.2f} grey levels). Camera "
                        "sensors leave measurable photon and read noise; generated images usually do not.", ai=llr))
    else:
        res.add(Finding("noise_sensor_level", "Sensor Noise Floor Present",
                        f"Smooth regions carry a natural noise floor (sigma {sigma_flat:.2f}).", ai=llr))

    if chan_corr is not None:
        llr = lookup("channel_corr", chan_corr)
        if llr >= 0.3:
            res.add(Finding("noise_channel_decoupled", "Synthetic Noise Pattern: Decoupled Channels",
                            f"Residual noise is weakly correlated between colour channels (r = {chan_corr:.2f}). "
                            "Demosaicing couples camera noise across channels.", ai=llr))
        elif llr <= -0.3:
            res.add(Finding("noise_channel_coupled", "Demosaiced Noise Coupling",
                            f"Noise is strongly correlated across colour channels (r = {chan_corr:.2f}), as camera "
                            "demosaicing produces.", ai=llr))

    if kurt is not None:
        llr = lookup("kurtosis", kurt)
        if llr >= 0.3:
            res.add(Finding("noise_heavy_tailed", "Synthetic Noise Pattern: Non-Gaussian",
                            f"The residual in smooth regions is sparse and heavy-tailed (kurtosis {kurt:.0f}); "
                            "sensor noise is close to Gaussian (kurtosis about 3).", ai=llr))
        elif llr <= -0.3:
            res.add(Finding("noise_gaussian", "Gaussian Sensor Noise",
                            f"Smooth-region residual is near-Gaussian (kurtosis {kurt:.1f}), like sensor noise.",
                            ai=llr))

    if noise_cv is not None:
        llr = lookup("inhomogeneity", noise_cv)
        if llr >= 0.3:
            res.add(Finding("noise_inhomogeneous", "Synthetic Noise Pattern: Inconsistent",
                            f"Noise strength varies {noise_cv:.0%} between equally bright smooth regions; physical "
                            "sensor noise depends on brightness, not location.", ai=llr))
        elif llr <= -0.3:
            res.add(Finding("noise_homogeneous", "Homogeneous Sensor Noise",
                            "Noise strength is uniform across equally bright regions, as expected from one sensor.",
                            ai=llr))


def _localise(res, sigma, texture, mean, valid, sigma_flat):
    """Detect a compact region whose noise level departs from the image-wide model."""
    if sigma_flat < 0.8 or valid.sum() < 48:
        return
    cand = valid & (texture <= np.percentile(texture[valid], 50))
    if cand.sum() < 32:
        return
    bins = np.clip((mean / 256 * 6).astype(int), 0, 5)
    expected = np.zeros_like(sigma)
    for k in range(6):
        sel = cand & (bins == k)
        if sel.sum() >= 4:
            expected[bins == k] = np.median(sigma[sel])
    ok = cand & (expected > 0)
    ratio = np.where(ok, np.log((sigma + 0.05) / (expected + 0.05)), 0.0)
    smooth = ndimage.uniform_filter(ratio, 3) / np.maximum(ndimage.uniform_filter(ok.astype(float), 3), 1e-3)
    best = 0.0
    for sign in (1, -1):
        mask = ok & (sign * smooth > 0.6)
        labels, n = ndimage.label(mask)
        if n:
            sizes = ndimage.sum(mask, labels, np.arange(1, n + 1))
            frac = float(sizes.max() / ok.sum())
            if 0.03 <= frac <= 0.35 and sizes.max() >= 6:
                best = max(best, frac)
    res.measurements["noise_outlier_region_fraction"] = best
    if best:
        res.add(Finding("noise_region", "Localised Noise Mismatch",
                        f"A contiguous region ({best:.0%} of smooth areas) has a noise level inconsistent with the "
                        "rest of the image at equal brightness, suggesting content from another source.",
                        manip=1.0))
