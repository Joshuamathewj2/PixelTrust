# PixelTrust Backend: Model-Free Image Forensics

The backend decides whether an uploaded image is **AI-generated**, **manipulated**, **authentic**, or
**inconclusive** using classical signal processing, statistics and file-format forensics only.
There is no neural network, no pretrained model and no external AI API. Every point of the score
traces back to a named, physically motivated measurement.

## How it works

Five independent analyzers each turn measurements into evidence: a signed log-likelihood ratio for
two hypotheses (*AI-generated* and *locally manipulated*). The engine sums the evidence on top of a
prior (naive-Bayes fusion), with per-module caps so that correlated cues from one analyzer cannot
masquerade as independent proof.

| Module | What it measures | Why it works |
|---|---|---|
| `metadata.py` | C2PA manifests, IPTC `DigitalSourceType`, embedded generation parameters (A1111, ComfyUI, NovelAI, InvokeAI, Fooocus, Midjourney job IDs), generator names, camera EXIF integrity (make/model/exposure/MakerNote/GPS), EXIF-thumbnail vs image consistency, editing software, generator-native resolutions | Generators and AI platforms declare provenance; cameras write rich, internally consistent EXIF; cropping leaves a mismatched embedded preview |
| `cfa.py` | Bayer colour-filter-array demosaicing traces: the 2x2 periodic linear-prediction error of the green quincunx (plus R/B layout), tested for binomial significance; localised loss of the pattern | A camera sensor interpolates two of three colours per pixel, which generators never reproduce. A region without the pattern inside an image that has it is a splice or in-painting |
| `noise.py` | Immerkaer sensor-noise level in flat regions, its homogeneity across equally bright regions, residual kurtosis, cross-channel noise correlation, localised noise mismatch | Photon/read noise is Gaussian, brightness-dependent and channel-coupled by demosaicing; generated "noise" is sparse, content-dependent and decoupled |
| `spectral.py` | Welch power spectrum of the high-pass residual: peaks at odd multiples of 1/16 cycle/pixel, fine-scale energy versus the power-law trend, mid-band slope | Learned up-samplers (VAE decoders, transposed convolutions, patch embeddings) leave periodic peaks. Odd 1/16 frequencies are immune to JPEG's 8x8 grid. Lens and demosaicing blur soften real photos' finest octave |
| `jpeg.py` | Quantisation-table quality estimate, 8x8 block-grid phase (crop + recompress), hidden JPEG history in PNG/WebP, texture-normalised error-level analysis (ELA) | Compression history is hard to fake consistently; pasted regions recompress differently from their surroundings |

### Decision rule

* `p = sigmoid(prior + sum of capped evidence)` for each hypothesis.
* **AI-generated** needs `p_ai >= 0.73`. For a *re-shared* JPEG (no camera EXIF, no generator-native
  size, no provenance) it needs `p_ai >= 0.92`, because resizing and recompression make real photos
  look statistically "cleaner".
* **Manipulated** needs `p_manip >= 0.5`. **Authentic** needs both probabilities `<= 0.25`.
  Everything else is **inconclusive**. The summary says when the evidence leans towards AI.
* `score` is the probability of an unedited capture, kept inside the band the frontend expects
  (`>80` authentic, `51-80` caution, `<=50` high risk).

All weights and thresholds live in `forensics/calibration.py`, fitted on labelled data
(see [CALIBRATION.md](CALIBRATION.md) for the procedure and held-out accuracy).

## API

`POST /verify` (alias `POST /analyze`): `multipart/form-data` with fields `image` (file, required)
and `domain` (`food-delivery` | `fake-news` | `legal-evidence` | `online-marketplaces`, optional).

```jsonc
{
  "score": 12,                       // 0-100 trust score (higher = more trustworthy)
  "classification": "ai_generated",  // ai_generated | manipulated | authentic | inconclusive
  "confidence": "high",              // high | medium | low
  "ai_probability": 0.9731,
  "manipulation_probability": 0.0998,
  "risk_level": "High Risk (Likely AI-Generated / Fake)",
  "verdict": "WARNING: IMAGE SHOWS STRONG SIGNS OF AI GENERATION",
  "summary": "The image is most likely AI-generated. Main concerns: ...",
  "domain_insight": "HIGH MISINFORMATION RISK. ...",
  "provenance_context": "direct",    // direct | reshared
  "signals": [ { "name": "...", "severity": "High|Medium|Low", "description": "...", "module": "spectral" } ],
  "authenticity_markers": [ { "name": "...", "description": "...", "module": "cfa" } ],
  "evidence": [ { "key": "upsampling_fingerprint", "ai_evidence": 1.85, "manipulation_evidence": 0, "...": "..." } ],
  "log_odds": { "ai": 3.59, "manipulation": -2.2, "by_module": { "spectral": { "ai": 2.4, "manipulation": 0 } } },
  "modules": { "cfa": { "applicable": true, "measurements": { "...": "..." } } },
  "image": { "format": "PNG", "width": 1024, "height": 1024, "sha256": "...", "...": "..." },
  "processing_ms": 812.4,
  "engine_version": "2.0.0"
}
```

Errors: `400` (no or empty file), `413` (over 25 MB, configurable with `PIXELTRUST_MAX_UPLOAD_MB`), `415`
(video), `422` (not a decodable image, or smaller than 64 px), `500` (unexpected). `GET /health`
returns the engine version.

## Running

```bash
cd backend
pip install -r requirements.txt
python api.py                 # development server on :5000
gunicorn api:app              # production (reads gunicorn.conf.py: 120 s timeout, worker recycling)
python -m pytest tests        # unit + API tests
```

## Limits

Classical forensics is strongest on files close to their source. Accuracy drops when an image has
been heavily downscaled and recompressed, because that process destroys the fine-grained traces
every detector relies on. The engine then prefers **inconclusive** over a false accusation.
Metadata can be forged or stripped, so explicit provenance is decisive when present, but its
absence is weak evidence. C2PA signatures are detected, not cryptographically verified.
