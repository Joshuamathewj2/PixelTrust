"""Frequency-domain fingerprint analysis.

Generators build images with learned up-sampling layers (transposed
convolutions, VAE decoders with an 8x latent stride, pixel-shuffle). These
leave periodic correlations in the high-frequency residual that show up as
sharp, isolated peaks on a regular lattice of the power spectrum. JPEG's 8x8
DCT also produces a lattice at multiples of 1/8, so the decision uses only the
odd multiples of 1/16, which block-based compression cannot create. Camera
images additionally lose energy in the finest octave (lens MTF, demosaicing).
"""

import numpy as np
from scipy import fft as sfft
from scipy import ndimage

from .evidence import Finding, ModuleResult


def _hann2d(n: int) -> np.ndarray:
    w = np.hanning(n).astype(np.float32)
    return np.outer(w, w)


def welch_spectrum(x: np.ndarray, tile: int, max_tiles: int = 16) -> np.ndarray:
    h, w = x.shape
    ys = np.linspace(0, h - tile, max(1, min(4, h // tile)), dtype=int)
    xs = np.linspace(0, w - tile, max(1, min(4, w // tile)), dtype=int)
    win = _hann2d(tile)
    acc = np.zeros((tile, tile), np.float64)
    n = 0
    for y in ys:
        for x0 in xs:
            t = x[y:y + tile, x0:x0 + tile]
            t = (t - t.mean()) * win
            acc += np.abs(sfft.fft2(t.astype(np.float32), workers=-1)) ** 2
            n += 1
            if n >= max_tiles:
                break
    return sfft.fftshift(acc / max(n, 1))


def _prominence(L: np.ndarray) -> np.ndarray:
    """Log-power above a local background that ignores the point's own peak."""
    # Mean of log-power over a 9x9 ring (3x3 core excluded): cheap and robust
    # because log compresses the influence of neighbouring peaks.
    s9 = ndimage.uniform_filter(L, 9, mode="wrap") * 81
    s3 = ndimage.uniform_filter(L, 3, mode="wrap") * 9
    prom = L - (s9 - s3) / 72
    c = L.shape[0] // 2
    fp1 = np.ones(17, bool)
    fp1[7:10] = False
    for r in (c - 1, c, c + 1):  # axis lines get a 1-D background along the axis
        prom[r, :] = L[r, :] - ndimage.median_filter(L[r, :], footprint=fp1, mode="wrap")
        prom[:, r] = L[:, r] - ndimage.median_filter(L[:, r], footprint=fp1, mode="wrap")
    return prom


def lattice_points(n: int, period: int):
    c = n // 2
    step = n // period
    pts = []
    for ky in range(-(period // 2), period // 2):
        for kx in range(-(period // 2), period // 2):
            if ky == 0 and kx == 0:
                continue
            pts.append(((c + ky * step) % n, (c + kx * step) % n))
    return pts


def analyze(img) -> ModuleResult:
    res = ModuleResult("spectral")
    meas = res.measurements
    gray = img.gray
    side = min(gray.shape)
    if side < 256:
        res.applicable = False
        res.note = "Image too small for spectral analysis"
        return res
    tile = 512 if side >= 1024 else 256

    resid = gray - ndimage.uniform_filter(gray, 3)
    P = welch_spectrum(resid, tile)
    L = np.log(P + 1e-9)
    prom = _prominence(L)
    peak = ndimage.maximum_filter(prom, size=3, mode="wrap")
    c = tile // 2

    step8 = tile // 8
    lat8 = lattice_points(tile, 8)
    lat_vals = np.array([peak[p] for p in lat8])
    meas["lattice8_mean_prominence"] = float(lat_vals.mean())
    meas["lattice8_peaks"] = int((lat_vals > 1.0).sum())
    # Odd multiples of 1/16: off the JPEG 8x8 lattice by construction.
    lat16 = [p for p in lattice_points(tile, 16)
             if not ((p[0] - c) % step8 == 0 and (p[1] - c) % step8 == 0)]
    p16 = np.array([peak[p] for p in lat16])
    meas["lattice16_odd_prominence"] = float(p16.mean())
    meas["lattice16_odd_peaks"] = int((p16 > 1.0).sum())

    # Radial power profile of the image itself: slope in mid band, tail deviation.
    Pg = welch_spectrum(gray, tile)
    yy, xx = np.mgrid[:tile, :tile]
    r_int = np.hypot(yy - c, xx - c).astype(int)
    radial = ndimage.mean(Pg, labels=r_int, index=np.arange(1, c))
    f = np.arange(1, c) / tile
    lf, lp = np.log(f), np.log(radial + 1e-9)
    mid_sel = (f > 0.03) & (f < 0.15)
    slope, icpt = np.polyfit(lf[mid_sel], lp[mid_sel], 1)
    hi_sel = (f > 0.3) & (f < 0.48)
    tail_dev = float(np.mean(lp[hi_sel] - (slope * lf[hi_sel] + icpt)))
    meas.update(spectral_slope=float(slope), hf_tail_deviation=tail_dev)

    _interpret(res, meas)
    return res


def _interpret(res, meas):
    from .calibration import lookup
    p16 = meas["lattice16_odd_prominence"]
    llr = lookup("p16odd", p16)
    if llr > 0:
        res.add(Finding("upsampling_fingerprint", "Grid Artifacts: Generator Up-sampling",
                        f"The noise spectrum shows periodic peaks at odd multiples of 1/16 cycle per pixel "
                        f"(mean prominence {p16:.2f}, {meas['lattice16_odd_peaks']} strong peaks). JPEG compression "
                        "cannot create these frequencies; the learned up-sampling layers of diffusion and GAN "
                        "decoders do.", ai=llr))
    else:
        res.add(Finding("smooth_spectrum", "No Up-sampling Fingerprint",
                        "The noise spectrum is free of the periodic up-sampling peaks left by image generators.",
                        ai=llr))
    td = meas["hf_tail_deviation"]
    llr = lookup("hf_tail", td)
    if llr >= 0.3:
        res.add(Finding("hf_excess", "Synthetic Pixel-Level Sharpness",
                        f"The finest-scale detail sits {td:+.1f} log-units relative to the natural power-law "
                        "trend. Camera optics and demosaicing soften this band; rendered images often do not.",
                        ai=llr))
    elif llr <= -0.3:
        res.add(Finding("optical_softness", "Optical Detail Roll-off",
                        "Fine detail falls off the way lens blur and demosaicing shape real photographs.", ai=llr))
    slope = meas["spectral_slope"]
    llr = lookup("slope", slope)
    if llr >= 0.3:
        res.add(Finding("generator_falloff", "Generator-like Spectral Falloff",
                        f"The power spectrum falls off with slope {slope:.2f}, the range typical of native "
                        "generator output.", ai=llr))
    elif llr <= -0.3:
        res.add(Finding("photographic_spectrum", "Photographic Spectral Falloff",
                        f"The power spectrum is flatter (slope {slope:.2f}) than native generator output, as is "
                        "typical of detailed photographs, especially high-resolution ones scaled down.", ai=llr))
