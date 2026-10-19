"""Decision thresholds and evidence weights for the statistical detectors.

Every table maps a measured statistic to a natural-log likelihood ratio
log P(value | AI) / P(value | camera). They were fitted on the tuning half of
a labelled set (camera originals from 40+ makes vs. DALL-E 3, Midjourney v5,
FLUX.1, SDXL, RealVisXL, ADM, GLIDE, VQDM, Wukong and BigGAN), pooled over
original files and resized + re-compressed copies, then made monotone and
shrunk by 20% because the features are not independent; the shrinkage, the
module caps and the decision thresholds were grid-searched on the tuning half
to maximise detection subject to <=5% false accusations of real photos. See
backend/CALIBRATION.md for the procedure and held-out accuracy.

Table format: list of (upper_bound, llr); the first bound the value is below
wins, and the final entry uses ``inf``.
"""

INF = float("inf")

BINS = {
    # Mean spectral prominence at odd multiples of 1/16 cycle/pixel. JPEG's 8x8
    # grid cannot produce these frequencies; stacked learned up-samplers and
    # patch embeddings do.
    "p16odd": [(0.58, -1.0), (0.65, 0.4), (0.75, 0.4), (0.90, 1.05), (1.10, 1.85), (INF, 2.1)],
    # Residual energy above the power-law trend at the finest scales (camera
    # optics + demosaicing soften the last octave; generators render it crisp).
    "hf_tail": [(-1.2, -0.8), (-0.6, -0.4), (0.0, 0.5), (INF, 0.7)],
    # Mid-band power-law slope. Down-scaled photographs pack extra scene detail
    # into each pixel and come out flatter than native generator output.
    "slope": [(-3.2, -0.15), (-2.5, 0.4), (-2.1, 0.0), (INF, -1.15)],
    # Noise sigma in the flattest regions (grey levels).
    "sigma_flat": [(0.15, 1.3), (0.30, 0.6), (0.50, -0.27), (INF, -0.5)],
    # Kurtosis of the flat-region residual (sensor noise is near-Gaussian).
    "kurtosis": [(5.0, -0.25), (15.0, -0.65), (40.0, -0.15), (150.0, 0.55), (INF, 1.4)],
    # Robust CV of noise level among equally bright flat blocks.
    "inhomogeneity": [(0.12, -0.8), (0.20, 0.07), (INF, 0.6)],
    # Correlation of the noise residual between colour channels.
    "channel_corr": [(0.50, 2.0), (0.80, 0.3), (0.95, -0.1), (INF, -0.65)],
}


def lookup(name: str, value: float) -> float:
    for bound, llr in BINS[name]:
        if value < bound:
            return llr
    return BINS[name][-1][1]


# CFA tiers: (min block consistency, min |green contrast|, min binomial z).
CFA_STRONG = (0.93, 0.10, 8.0)
CFA_PARTIAL = (0.85, 0.04, 5.0)
CFA_STRONG_LLR = -3.0
CFA_PARTIAL_LLR = -2.0
CFA_ABSENT_LLR = 0.3

# Error-level analysis: minimum region z-score and size bounds (fraction).
ELA_MIN_Z = 4.0
ELA_FRACTION = (0.02, 0.30)

# Prior log-odds before any evidence (0 = neutral).
PRIOR_AI = 0.0
PRIOR_MANIP = -2.2

# Per-module caps on summed evidence (|log-odds|); metadata provenance is uncapped.
MODULE_CAPS = {"cfa": 3.0, "noise": 1.6, "spectral": 3.0, "jpeg": 2.5, "metadata": None}

# Decision rule on posterior probabilities. An "AI" verdict needs p >= 0.73
# (log-odds 1.0): marginal cases are reported as inconclusive-leaning-AI rather
# than accusing a real photo on near coin-flip evidence.
AI_THRESHOLD = 0.73
AUTHENTIC_THRESHOLD = 0.25
# A JPEG with no camera EXIF, no generator-native size and no provenance is
# typically a re-shared image whose resizing and recompression push camera
# statistics toward the synthetic side. A verdict of "AI" then needs this much
# more evidence (log-odds), which held false accusations under 5% on held-out
# data at every degradation level tested.
UNKNOWN_PROVENANCE_AI_LOGIT = 2.5
