"""Image decoding and preparation for forensic analysis.

Pixel-level detectors (CFA, JPEG grid, spectral peaks) depend on the exact
pixel lattice stored in the file, so we never rotate, resize or colour-manage
the pixels we analyse. EXIF orientation is deliberately ignored here.
"""

import hashlib
import io
from dataclasses import dataclass, field

import numpy as np
from PIL import Image, ImageFile, UnidentifiedImageError

MAX_PIXELS = 80_000_000
# Largest centre crop analysed by the pixel-statistics modules. Native
# resolution matters far more than coverage, so we crop instead of resizing.
ANALYSIS_SIDE = 1536

Image.MAX_IMAGE_PIXELS = MAX_PIXELS
ImageFile.LOAD_TRUNCATED_IMAGES = False


class ImageLoadError(ValueError):
    """Raised when the uploaded bytes are not a decodable still image."""


@dataclass
class LoadedImage:
    raw: bytes
    pil: Image.Image
    format: str
    width: int
    height: int
    mode: str
    sha256: str
    has_alpha: bool
    frames: int
    # Float32 arrays in the 0..255 range of the analysis crop (native pixels).
    rgb: np.ndarray = field(repr=False)
    gray: np.ndarray = field(repr=False)
    crop_offset: tuple = (0, 0)
    bit_depth: int = 8

    @property
    def is_jpeg(self) -> bool:
        # MPO (multi-picture JPEG) is what many cameras write; the primary image is a plain JPEG.
        return self.format in ("JPEG", "MPO")

    @property
    def is_lossless(self) -> bool:
        if self.format == "PNG" or self.format in ("BMP", "TIFF"):
            return True
        if self.format == "WEBP":
            return bool(self.pil.info.get("lossless"))
        return False


def _to_rgb_array(img: Image.Image):
    """Convert any PIL mode to float32 RGB 0..255, returning (array, bit_depth, has_alpha)."""
    mode = img.mode
    has_alpha = mode in ("RGBA", "LA", "PA") or (mode == "P" and "transparency" in img.info)
    bit_depth = 8
    if mode in ("I;16", "I;16B", "I;16L", "I"):
        arr = np.asarray(img, dtype=np.float32)
        peak = 65535.0 if arr.max() > 255 else 255.0
        bit_depth = 16 if peak > 255 else 8
        arr = arr * (255.0 / peak)
        arr = np.repeat(arr[..., None], 3, axis=2)
        return arr, bit_depth, has_alpha
    if mode == "F":
        arr = np.asarray(img, dtype=np.float32)
        arr = np.clip(arr * (255.0 if arr.max() <= 1.0 else 1.0), 0, 255)
        return np.repeat(arr[..., None], 3, axis=2), 32, has_alpha
    if mode != "RGB":
        img = img.convert("RGB")
    return np.asarray(img, dtype=np.float32), bit_depth, has_alpha


def _crop_origin(h: int, w: int, side: int):
    # Offsets are multiples of 16 so JPEG 8x8 blocks, 4:2:0 chroma MCUs and the
    # 2x2 Bayer lattice keep their phase inside the crop.
    y0 = max(0, ((h - side) // 2) // 16 * 16)
    x0 = max(0, ((w - side) // 2) // 16 * 16)
    return y0, x0


def load_image(data: bytes) -> LoadedImage:
    if not data:
        raise ImageLoadError("Empty upload")
    try:
        probe = Image.open(io.BytesIO(data))
        probe.verify()
        img = Image.open(io.BytesIO(data))
        img.load()
    except Image.DecompressionBombError as exc:
        raise ImageLoadError(f"Image exceeds the {MAX_PIXELS // 1_000_000} MP limit") from exc
    except (UnidentifiedImageError, OSError, SyntaxError, ValueError) as exc:
        raise ImageLoadError("File is not a supported or intact image") from exc

    fmt = (img.format or "UNKNOWN").upper()
    frames = getattr(img, "n_frames", 1) or 1
    if frames > 1:
        img.seek(0)

    w, h = img.size
    if min(h, w) < 64:
        raise ImageLoadError("Image is too small for forensic analysis (min 64 px)")
    y0, x0 = _crop_origin(h, w, ANALYSIS_SIDE)
    region = img.crop((x0, y0, min(w, x0 + ANALYSIS_SIDE), min(h, y0 + ANALYSIS_SIDE)))
    rgb, bit_depth, has_alpha = _to_rgb_array(region)
    rgb = np.ascontiguousarray(rgb)
    offset = (y0, x0)
    gray = (0.299 * rgb[..., 0] + 0.587 * rgb[..., 1] + 0.114 * rgb[..., 2]).astype(np.float32)

    return LoadedImage(
        raw=data,
        pil=img,
        format=fmt,
        width=w,
        height=h,
        mode=img.mode,
        sha256=hashlib.sha256(data).hexdigest(),
        has_alpha=has_alpha,
        frames=frames,
        rgb=rgb,
        gray=gray,
        crop_offset=offset,
        bit_depth=bit_depth,
    )
