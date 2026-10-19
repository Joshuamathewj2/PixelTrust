"""Metadata and provenance analysis.

This is the highest-precision layer: generators and AI-aware platforms often
leave explicit provenance (C2PA manifests, IPTC DigitalSourceType, prompt
parameters), while camera captures carry rich, internally consistent EXIF.
Metadata can be stripped or forged, so absence of evidence is weighted
lightly and camera EXIF is treated as supportive rather than conclusive.
"""

import io
import re
import struct

import numpy as np
from PIL import Image

from .evidence import Finding, ModuleResult

# --- tag ids -----------------------------------------------------------------
T_MAKE, T_MODEL, T_SOFTWARE, T_DATETIME = 0x010F, 0x0110, 0x0131, 0x0132
T_DESCRIPTION, T_ARTIST = 0x010E, 0x013B
EXIF_IFD, GPS_IFD = 0x8769, 0x8825
T_EXPOSURE, T_FNUMBER, T_ISO, T_FOCAL = 0x829A, 0x829D, 0x8827, 0x920A
T_DT_ORIGINAL, T_MAKERNOTE, T_USERCOMMENT = 0x9003, 0x927C, 0x9286
T_LENS_MODEL, T_EXIF_W, T_EXIF_H = 0xA434, 0xA002, 0xA003

# --- generator signatures (searched in metadata text only, never pixel data) --
GENERATOR_PATTERNS = [
    (r"stable[\s_-]?diffusion", "Stable Diffusion"),
    (r"\bsdxl\b", "Stable Diffusion XL"),
    (r"midjourney", "Midjourney"),
    (r"job id:\s*[0-9a-f]{8}-[0-9a-f]{4}-", "Midjourney"),
    (r"\bdall[\s·\-_.]?e\b", "DALL-E"),
    (r"\bopenai\b|chatgpt|gpt-4o|gpt-image|\bsora\b", "OpenAI"),
    (r"novel\s?ai", "NovelAI"),
    (r"comfy\s?ui", "ComfyUI"),
    (r"automatic1111|stable-diffusion-webui|\ba1111\b", "AUTOMATIC1111"),
    (r"invoke\s?ai", "InvokeAI"),
    (r"\bfooocus\b", "Fooocus"),
    (r"adobe firefly|firefly image", "Adobe Firefly"),
    (r"made with google ai|\bimagen\s?\d?\b|google gemini|gemini image|synthid", "Google Imagen/Gemini"),
    (r"\bflux\.?1\b|black forest labs", "FLUX"),
    (r"leonardo\.?ai", "Leonardo.Ai"),
    (r"ideogram", "Ideogram"),
    (r"dreamstudio", "DreamStudio"),
    (r"nightcafe", "NightCafe"),
    (r"craiyon", "Craiyon"),
    (r"playground\s?(ai|v\d)", "Playground"),
    (r"bing image creator|image creator from (microsoft|designer)|microsoft designer", "Microsoft Designer"),
    (r"\bgrok\b|\baurora\b.*xai", "xAI Grok"),
    (r"\bdreamina\b|\bseedream\b", "ByteDance Dreamina"),
    (r"\bkling\b|\bhunyuan\b|\bkandinsky\b", "Generative model"),
    (r"artbreeder|starryai|wombo|deepai\.org|civitai|tensor\.art|seaart|pixai|\bkrea\.ai\b|recraft", "Generative service"),
    (r"draw things", "Draw Things"),
]
# Structured traces of diffusion pipelines (prompt dumps, sampler settings).
PIPELINE_PATTERNS = [
    r"negative prompt:",
    r"\bsampler:\s*\w",
    r"cfg scale:\s*\d",
    r"\bsteps:\s*\d+\s*,",
    r'"class_type"\s*:',
    r'"ksampler',
    r"\bclip skip:\s*\d",
    r"\bdenoising strength:\s*\d",
]
PIPELINE_PNG_KEYS = {"parameters", "prompt", "workflow", "sd-metadata", "dream",
                     "invokeai_metadata", "invokeai_graph", "fooocus_scheme", "generation_data"}

EDITOR_PATTERNS = [
    (r"photoshop", "Adobe Photoshop", 0.6),
    (r"\bgimp\b", "GIMP", 0.6),
    (r"affinity photo", "Affinity Photo", 0.6),
    (r"pixelmator", "Pixelmator", 0.5),
    (r"photopea", "Photopea", 0.6),
    (r"paint\.net", "Paint.NET", 0.5),
    (r"snapseed|picsart|facetune|meitu|airbrush|remini|faceapp|canva|perfect365|beautyplus", "Mobile photo editor", 0.8),
    (r"luminar", "Luminar", 0.5),
    (r"lightroom|capture one|darktable|rawtherapee|dxo|camera raw", "RAW developer", 0.15),
]

DIGITAL_SOURCE_TYPES = {
    "trainedalgorithmicmedia": ("ai", "Content declared as created by a trained generative model"),
    "compositewithtrainedalgorithmicmedia": ("ai-edit", "Content declared as a capture edited with generative AI"),
    "algorithmicmedia": ("synthetic", "Content declared as purely algorithmic (computer-generated)"),
    "compositesynthetic": ("synthetic-composite", "Content declared as a composite including synthetic elements"),
    "digitalcapture": ("capture", "Content declared as an original digital capture"),
}

C2PA_AI_PATTERNS = [
    rb"trainedalgorithmicmedia", rb"c2pa\.ai", rb"openai", rb"dall", rb"chatgpt", rb"gpt-4o", rb"sora",
    rb"firefly", rb"bing", rb"microsoft_responsible_ai", rb"designer", rb"imagen", rb"gemini",
    rb"google ai", rb"midjourney", rb"stability", rb"meta ai", rb"ideogram", rb"leonardo",
]

# Native output resolutions of popular generators (width, height); both
# orientations are added below.
GENERATOR_RESOLUTIONS = {
    (256, 256), (512, 512), (768, 768), (1024, 1024), (1536, 1536), (2048, 2048),
    (512, 768), (640, 960), (1024, 1792), (1024, 1536), (896, 1152), (832, 1216), (768, 1344),
    (640, 1536), (816, 1456), (928, 1232), (896, 1344), (704, 1408), (928, 1664),
    (1104, 1472), (1056, 1584), (1328, 1328), (1632, 2912), (1792, 2368), (1856, 2464),
    (1024, 1280), (1344, 1728), (1152, 2048), (864, 1536), (1024, 1360), (2048, 2560),
    (1024, 1408), (1408, 2112),
}
# Deliberately excluded: sizes that real photos are routinely resized to by
# phones and social platforms (1080x1350, 960x1280, 1200x1600, 1024x768 ...).
GENERATOR_RESOLUTIONS |= {(h, w) for (w, h) in GENERATOR_RESOLUTIONS}


# --- container parsing ---------------------------------------------------------
def _jpeg_segments(raw: bytes):
    """Yield (marker, payload) for JPEG header segments up to SOS."""
    if raw[:2] != b"\xff\xd8":
        return
    i, n = 2, len(raw)
    while i + 4 <= n:
        if raw[i] != 0xFF:
            i += 1
            continue
        marker = raw[i + 1]
        if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7 or marker == 0xFF:
            i += 1 if marker == 0xFF else 2
            continue
        if marker == 0xD9:
            return
        seg_len = struct.unpack(">H", raw[i + 2:i + 4])[0]
        yield marker, raw[i + 4:i + 2 + seg_len]
        if marker == 0xDA:
            return
        i += 2 + seg_len


def _png_chunks(raw: bytes):
    if raw[:8] != b"\x89PNG\r\n\x1a\n":
        return
    i, n = 8, len(raw)
    while i + 8 <= n:
        length = struct.unpack(">I", raw[i:i + 4])[0]
        ctype = raw[i + 4:i + 8]
        yield ctype, raw[i + 8:i + 8 + length]
        i += 12 + length
        if ctype == b"IEND":
            return


def _riff_chunks(raw: bytes):
    if raw[:4] != b"RIFF" or raw[8:12] != b"WEBP":
        return
    i, n = 12, len(raw)
    while i + 8 <= n:
        ctype = raw[i:i + 4]
        length = struct.unpack("<I", raw[i + 4:i + 8])[0]
        yield ctype, raw[i + 8:i + 8 + length]
        i += 8 + length + (length & 1)


def _extract_c2pa(raw: bytes, fmt: str) -> bytes:
    blobs = []
    if fmt == "JPEG":
        blobs = [p for m, p in _jpeg_segments(raw) if m == 0xEB]
    elif fmt == "PNG":
        blobs = [p for t, p in _png_chunks(raw) if t == b"caBX"]
    elif fmt == "WEBP":
        blobs = [p for t, p in _riff_chunks(raw) if t == b"C2PA"]
    blob = b"".join(blobs)
    if b"c2pa" in blob.lower():
        return blob
    # Fallback for other containers (HEIF/AVIF boxes, sidecar-like embedding).
    idx = raw.find(b"c2pa")
    if idx >= 0 and raw.find(b"jumb", max(0, idx - 4096), idx + 4096) >= 0:
        return raw[max(0, idx - 4096): idx + 262144]
    return b""


def _extract_xmp(raw: bytes) -> str:
    packets, start = [], 0
    while True:
        a = raw.find(b"<x:xmpmeta", start)
        if a < 0:
            break
        b = raw.find(b"</x:xmpmeta>", a)
        if b < 0:
            b = min(len(raw), a + 65536)
        packets.append(raw[a:b + 12].decode("utf-8", "ignore"))
        start = b + 12
    return "\n".join(packets)


def _decode_text(value) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, bytes):
        body = value
        for prefix in (b"UNICODE\x00", b"ASCII\x00\x00\x00", b"\x00" * 8):
            if body.startswith(prefix):
                body = body[8:]
                break
        candidates = [body.decode("latin-1", "ignore")]
        if len(body) >= 4:
            candidates += [body.decode("utf-16-be", "ignore"), body.decode("utf-16-le", "ignore")]
        return max(candidates, key=lambda s: sum(32 <= ord(c) < 127 for c in s))
    if isinstance(value, (tuple, list)):
        return " ".join(_decode_text(v) for v in value)
    return ""


def _clean(s) -> str:
    s = _decode_text(s).replace("\x00", "").strip()
    return s[:200]


def _exif_thumbnail(exif_bytes: bytes):
    """Return the IFD1 JPEG thumbnail stored inside an EXIF APP1 payload, if any."""
    if not exif_bytes:
        return None
    tiff = exif_bytes[6:] if exif_bytes.startswith(b"Exif\x00\x00") else exif_bytes
    if len(tiff) < 8 or tiff[:2] not in (b"II", b"MM"):
        return None
    e = "<" if tiff[:2] == b"II" else ">"
    try:
        ifd0 = struct.unpack(e + "I", tiff[4:8])[0]
        count = struct.unpack(e + "H", tiff[ifd0:ifd0 + 2])[0]
        ifd1 = struct.unpack(e + "I", tiff[ifd0 + 2 + 12 * count: ifd0 + 6 + 12 * count])[0]
        if not ifd1 or ifd1 >= len(tiff):
            return None
        count1 = struct.unpack(e + "H", tiff[ifd1:ifd1 + 2])[0]
        off = length = None
        for k in range(count1):
            entry = tiff[ifd1 + 2 + 12 * k: ifd1 + 14 + 12 * k]
            tag, typ = struct.unpack(e + "HH", entry[:4])
            val = struct.unpack(e + ("H" if typ == 3 else "I"), entry[8:10] if typ == 3 else entry[8:12])[0]
            if tag == 0x0201:
                off = val
            elif tag == 0x0202:
                length = val
        if off and length and off + length <= len(tiff):
            thumb = Image.open(io.BytesIO(tiff[off:off + length]))
            thumb.load()
            return thumb.convert("L")
    except (struct.error, OSError, ValueError, SyntaxError):
        return None
    return None


def _trim_letterbox(arr: np.ndarray) -> np.ndarray:
    """Remove the black/white bars some cameras add to fixed-size thumbnails."""
    rows = np.where([(r.std() > 2 or 12 < r.mean() < 243) for r in arr])[0]
    cols = np.where([(c.std() > 2 or 12 < c.mean() < 243) for c in arr.T])[0]
    if len(rows) < 8 or len(cols) < 8:
        return arr
    return arr[rows[0]:rows[-1] + 1, cols[0]:cols[-1] + 1]


def _compare_thumbnail(thumb: Image.Image, main: Image.Image):
    """Return (aspect_mismatch, correlation) between EXIF thumbnail and main image."""
    t = _trim_letterbox(np.asarray(thumb, dtype=np.float32))
    th, tw = t.shape
    mw, mh = main.size
    ar_t, ar_m = tw / th, mw / mh
    mismatch = min(abs(ar_t - ar_m), abs(1 / ar_t - ar_m)) / ar_m
    m = np.asarray(main.convert("L").resize((tw, th), Image.BILINEAR), dtype=np.float32)
    candidates = [m]
    if abs(1 / ar_t - ar_m) / ar_m < 0.05:  # thumbnail stored rotated
        mr = np.asarray(main.convert("L").resize((th, tw), Image.BILINEAR), dtype=np.float32)
        candidates += [np.rot90(mr, 1), np.rot90(mr, -1)]
    best = -1.0
    for c in candidates:
        if c.shape != t.shape:
            continue
        a, b = t - t.mean(), c - c.mean()
        denom = np.sqrt((a * a).sum() * (b * b).sum()) + 1e-6
        best = max(best, float((a * b).sum() / denom))
    return mismatch, best


def analyze(img) -> ModuleResult:
    res = ModuleResult("metadata")
    raw, pil = img.raw, img.pil
    fmt = "JPEG" if img.is_jpeg else img.format
    meas = res.measurements

    # ---- EXIF -----------------------------------------------------------------
    try:
        exif = pil.getexif()
    except Exception:
        exif = {}
    ifd0 = dict(exif) if exif else {}
    exif_ifd, gps = {}, {}
    if exif:
        try:
            exif_ifd = dict(exif.get_ifd(EXIF_IFD))
            gps = dict(exif.get_ifd(GPS_IFD))
        except Exception:
            pass

    make, model = _clean(ifd0.get(T_MAKE, "")), _clean(ifd0.get(T_MODEL, ""))
    software = _clean(ifd0.get(T_SOFTWARE, ""))
    exposure_fields = sum(1 for t in (T_EXPOSURE, T_FNUMBER, T_ISO, T_FOCAL) if t in exif_ifd)
    maker_note = exif_ifd.get(T_MAKERNOTE, b"")
    maker_note_len = len(maker_note) if isinstance(maker_note, (bytes, str)) else 0
    meas.update(
        exif_present=bool(ifd0 or exif_ifd),
        camera_make=make or None,
        camera_model=model or None,
        software=software or None,
        exposure_fields=exposure_fields,
        maker_note_bytes=maker_note_len,
        datetime_original=_clean(exif_ifd.get(T_DT_ORIGINAL, "")) or None,
        lens=_clean(exif_ifd.get(T_LENS_MODEL, "")) or None,
        gps_present=len(gps) > 2,
    )

    # ---- collect every textual metadata field ---------------------------------
    texts = []
    for tag in (T_MAKE, T_MODEL, T_SOFTWARE, T_DESCRIPTION, T_ARTIST):
        if tag in ifd0:
            texts.append(_decode_text(ifd0[tag]))
    if T_USERCOMMENT in exif_ifd:
        texts.append(_decode_text(exif_ifd[T_USERCOMMENT]))
    png_keys = []
    for k, v in pil.info.items():
        if isinstance(v, (str, bytes)) and k not in ("icc_profile", "exif", "xmp"):
            if isinstance(v, bytes) and len(v) > 200000:
                continue
            texts.append(f"{k}: {_decode_text(v)}")
            png_keys.append(str(k).lower())
    if fmt == "JPEG":
        for marker, payload in _jpeg_segments(raw):
            if marker == 0xFE:
                texts.append(payload.decode("utf-8", "ignore"))
    xmp = _extract_xmp(raw)
    if xmp:
        texts.append(xmp)
    c2pa = _extract_c2pa(raw, fmt)
    meas.update(xmp_present=bool(xmp), c2pa_present=bool(c2pa), text_keys=png_keys[:20])
    blob = "\n".join(texts).lower()

    # ---- explicit provenance ---------------------------------------------------
    generators = sorted({name for pat, name in GENERATOR_PATTERNS if re.search(pat, blob)})
    pipeline_hits = [p for p in PIPELINE_PATTERNS if re.search(p, blob)]
    pipeline_keys = sorted(PIPELINE_PNG_KEYS.intersection(png_keys))
    meas.update(generator_signatures=generators, pipeline_traces=len(pipeline_hits) + len(pipeline_keys))

    dst = None
    if "digitalsourcetype" in blob:
        # Tokens overlap ("algorithmicmedia" sits inside "trainedalgorithmicmedia"),
        # so require a non-letter on both sides.
        for token, info in DIGITAL_SOURCE_TYPES.items():
            if re.search(r"(?<![a-z])" + token + r"(?![a-z])", blob):
                dst = (token, info)
                if info[0] != "capture":
                    break
    meas["digital_source_type"] = dst[0] if dst else None

    if c2pa:
        low = c2pa.lower()
        ai_hits = sorted({p.decode() for p in C2PA_AI_PATTERNS if p in low})
        meas["c2pa_ai_markers"] = ai_hits
        if b"compositewithtrainedalgorithmicmedia" in low:
            res.add(Finding("c2pa_ai_edit", "Metadata: C2PA Generative Edit",
                            "An embedded C2PA content-credential manifest records that generative AI was used "
                            "to edit this image.", ai=2.0, manip=4.0))
        elif ai_hits:
            res.add(Finding("c2pa_ai", "Metadata: C2PA AI Provenance",
                            "An embedded C2PA content-credential manifest identifies an AI generator "
                            f"({', '.join(ai_hits[:4])}). This is a first-party declaration of synthetic origin.",
                            ai=7.0))
        else:
            res.add(Finding("c2pa_capture", "C2PA Content Credentials",
                            "A C2PA manifest is embedded with no generative-AI assertion. (Signatures are not "
                            "cryptographically verified by this engine.)", ai=-1.5, manip=-0.5))

    if dst:
        kind, text = dst[1]
        if kind == "ai":
            res.add(Finding("iptc_ai", "Metadata: IPTC Synthetic Source",
                            f"{text} (IPTC DigitalSourceType = trainedAlgorithmicMedia).", ai=6.5))
        elif kind == "ai-edit":
            res.add(Finding("iptc_ai_edit", "Metadata: IPTC Generative Edit",
                            f"{text} (IPTC DigitalSourceType = compositeWithTrainedAlgorithmicMedia).",
                            ai=1.5, manip=3.5))
        elif kind in ("synthetic", "synthetic-composite"):
            res.add(Finding("iptc_synthetic", "Metadata: IPTC Synthetic Source", text + ".", ai=3.0, manip=1.0))
        elif kind == "capture":
            res.add(Finding("iptc_capture", "IPTC Digital Capture Declaration", text + ".", ai=-0.6))

    if pipeline_hits or pipeline_keys:
        res.add(Finding("generation_parameters", "Metadata: Generation Parameters",
                        "The file embeds diffusion-pipeline settings (prompt / sampler / CFG / seed"
                        + (f", keys: {', '.join(pipeline_keys)}" if pipeline_keys else "")
                        + "). These are written only by image-generation software.", ai=8.0))
    if generators:
        res.add(Finding("generator_signature", "Metadata: Generator Signature",
                        f"Metadata names a generative-AI tool: {', '.join(generators)}.",
                        ai=5.0 if not (pipeline_hits or pipeline_keys) else 1.0))

    # ---- camera provenance -----------------------------------------------------
    has_camera = bool(make and model and exposure_fields >= 3)
    meas["camera_capture_metadata"] = has_camera
    if has_camera:
        llr = -1.0
        detail = f"{make} {model}"
        if maker_note_len > 64:
            llr -= 0.8
            detail += ", proprietary MakerNote"
        if meas["datetime_original"]:
            llr -= 0.2
        if meas["gps_present"]:
            llr -= 0.2
        res.add(Finding("camera_exif", "Camera Capture Metadata",
                        f"Consistent camera EXIF present ({detail}; {exposure_fields} exposure parameters). "
                        "Metadata alone can be forged, so this is supporting evidence.", ai=llr, manip=-0.2))
    elif make or model:
        res.add(Finding("partial_camera_exif", "Metadata: Incomplete Camera EXIF",
                        f"Camera identity ({make} {model}) is present but exposure parameters are missing, "
                        "which is atypical of untouched captures.", ai=0.3, manip=0.3))

    for pat, name, weight in EDITOR_PATTERNS:
        if software and re.search(pat, software.lower()):
            res.add(Finding("editing_software", "Metadata: Editing Software",
                            f"The file was last written by {name} ('{software}'). Editing is not proof of "
                            "deception but means the pixels are not straight from the capture device.",
                            manip=weight))
            break

    # Recorded capture dimensions vs actual pixels.
    ew, eh = exif_ifd.get(T_EXIF_W), exif_ifd.get(T_EXIF_H)
    if isinstance(ew, int) and isinstance(eh, int) and ew > 0 and eh > 0 and has_camera:
        if {ew, eh} != {img.width, img.height}:
            ratio_diff = abs(ew / eh - img.width / img.height) / (img.width / img.height)
            ratio_diff_rot = abs(eh / ew - img.width / img.height) / (img.width / img.height)
            if min(ratio_diff, ratio_diff_rot) > 0.02:
                res.add(Finding("exif_dims_crop", "Metadata: Aspect Ratio Changed",
                                f"EXIF records a {ew}x{eh} capture but the image is {img.width}x{img.height} "
                                "with a different aspect ratio, so it was cropped after capture.", manip=0.6))

    # EXIF thumbnail vs main image (classic crop / content-replacement check).
    if fmt == "JPEG" and pil.info.get("exif"):
        thumb = _exif_thumbnail(pil.info["exif"])
        if thumb is not None and min(thumb.size) >= 32:
            mismatch, corr = _compare_thumbnail(thumb, pil)
            meas.update(thumbnail_aspect_mismatch=mismatch, thumbnail_correlation=corr)
            if mismatch > 0.06:
                res.add(Finding("thumbnail_aspect", "Metadata: Thumbnail Mismatch",
                                "The embedded EXIF preview has a different framing than the image, showing the "
                                "picture was cropped while the original preview was kept.", manip=1.5))
            elif corr < 0.75:
                res.add(Finding("thumbnail_content", "Metadata: Thumbnail Content Mismatch",
                                f"The embedded EXIF preview does not match the visible image (correlation "
                                f"{corr:.2f}); content was altered after capture.", manip=2.5))
            elif corr > 0.95 and has_camera:
                res.add(Finding("thumbnail_consistent", "EXIF Preview Consistent",
                                "The camera-generated EXIF preview matches the full image.", ai=-0.3, manip=-0.6))

    # ---- structural hints --------------------------------------------------------
    dims = (img.width, img.height)
    explicit_ai = any(f.ai >= 5 for f in res.findings)
    meas["generator_native_resolution"] = dims in GENERATOR_RESOLUTIONS
    if not has_camera and not explicit_ai:
        if dims in GENERATOR_RESOLUTIONS:
            res.add(Finding("generator_resolution", "Generator-Native Resolution",
                            f"{dims[0]}x{dims[1]} is a standard output size of popular diffusion models and "
                            "no camera metadata is present.", ai=1.2))
        elif dims[0] % 64 == 0 and dims[1] % 64 == 0 and max(dims) <= 2048:
            # Full-resolution sensors are often multiples of 64 (e.g. 4608x3456), so
            # only generator-scale images count.
            res.add(Finding("latent_grid_resolution", "Latent-Grid Dimensions",
                            f"Both dimensions ({dims[0]}x{dims[1]}) are multiples of 64, matching latent "
                            "diffusion sampling grids.", ai=0.3))
        if not meas["exif_present"] and not xmp and not c2pa and not png_keys:
            res.add(Finding("metadata_stripped", "Metadata Absent",
                            "The file carries no EXIF, XMP or provenance data. Generators and social platforms "
                            "both strip metadata, so this is weak evidence.", ai=0.3))
    return res
