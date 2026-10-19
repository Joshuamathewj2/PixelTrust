# Calibration and Measured Accuracy

All weights in `forensics/calibration.py` were derived from labelled data, not hand-tuned guesses.

## Dataset (350 images)

| Class | Source | n |
|---|---|---|
| Real | Unmodified camera originals from the `metadata-extractor-images` test corpus: 40+ makes (Canon, Nikon, Sony, Fujifilm, Olympus, Panasonic, Pentax, Minolta, Apple, Samsung, Google, HTC, Nokia, ...) | 90 |
| AI | DALL-E 3 (original PNG, and Telegram-recompressed JPEG), Midjourney v5, FLUX.1-dev, SDXL, RealVisXL, SDXL grids, ADM, GLIDE, VQDM, Wukong, BigGAN | 245 |

Each image is evaluated under four conditions:

* **original**: the file as published.
* **cropped**: 7% trimmed per side and saved as PNG. Metadata and native dimensions are lost but the pixels are untouched (pure pixel forensics).
* **social**: longest side 1080 px, JPEG q85, no metadata (a typical social-media upload).
* **reshared**: both classes scaled to 0.75x, JPEG q85, no metadata. This removes AI images' native size and pixel grid too, so it is the hardest test.

Files are split by a stable hash of the filename into a **tuning** half (bins, shrinkage, caps and thresholds
were fitted here) and a **holdout** half (never used for fitting).

## Procedure

1. `tools/run_benchmark.py` runs the engine and records every raw measurement.
2. `tools/fit_bins.py` computes binned log-likelihood ratios `log P(x|AI) / P(x|real)` per feature on the
   tuning half, pooled across conditions, with Laplace smoothing.
3. Bins were made monotone where the data allowed and shrunk by 20% for feature correlation. The
   shrinkage, the per-module caps and the two AI thresholds were then grid-searched to maximise
   detection subject to <=5% false accusations of real photos in every condition.
4. `tools/evaluate.py` reports the tables below.

Measured single-feature separability (AUC, original condition): period-16 lattice prominence 0.92,
residual kurtosis 0.77, noise inhomogeneity 0.75, high-frequency excess 0.71. Camera EXIF is present
in 91% of real photos and none of the AI images. Bayer CFA traces are found in about 38% of camera JPEGs
and in no AI image with enough area to test.

Several intuitive cues were tested and **removed** because the data contradicted them: JPEG-lattice
peaks (high-quality camera JPEGs produce them too), off-lattice periodic peaks, "too clean" noise as a
standalone rule, "multiple of 64" dimensions at sensor resolution (many sensors are 64-aligned), and
"hidden JPEG history in a PNG".

## Results: holdout half (43 real, 116 AI)

| Condition | Real: authentic | Real: inconclusive | **Real: falsely called AI** | **AI: detected** | AI: inconclusive | AI: called authentic |
|---|---|---|---|---|---|---|
| original | 93.0% | 4.7% | **0.0%** | **81.9%** | 16.4% | 1.7% |
| cropped  | 69.8% | 30.2% | **0.0%** | **62.9%** | 32.8% | 4.3% |
| social   | 30.2% | 65.1% | **4.7%** | **79.3%** | 19.8% | 0.9% |
| reshared | 46.5% | 53.5% | **0.0%** | **54.3%** | 44.8% | 0.9% |

Full set (90 real, 245 AI), detection by generator, original condition: ADM 100%, GLIDE 100%,
RealVisXL 100%, SDXL 100%, Wukong 100%, DALL-E 3 93%, FLUX 93%, VQDM 93%, Midjourney v5 90%,
DALL-E 3 via Telegram 67%, SDXL grids 10%, BigGAN 0% (128 px images are below the 256 px
spectral-analysis minimum).

Latency: median 0.7-1.5 s, p95 under 3 s per image on a modest 8-core desktop.

## Reading these numbers

* The engine is built to be **conservative**. A real photo is almost never accused (<=4.7% in every
  condition, 0% for original files). When the traces it relies on have been destroyed, it says
  **inconclusive** instead of guessing.
* An AI image is almost never certified as **authentic** (<=4.3%).
* Explicit provenance (C2PA, IPTC, generation parameters) is decisive whenever present. It is common
  on files straight from ChatGPT/DALL-E, Firefly, Gemini/Imagen, Stable Diffusion UIs and others,
  and it is not reflected in the pixel-only conditions above.
* The dataset is modest (350 images). Re-run `tools/fetch_dataset.py` and `tools/run_benchmark.py`
  with more data, and refit with `tools/fit_bins.py`, as new generators appear.
