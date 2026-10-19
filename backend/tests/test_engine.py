import io
import json
import os
import sys

import numpy as np
import pytest
from PIL import Image, PngImagePlugin
from scipy import ndimage

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from api import app  # noqa: E402
from forensics import ForensicEngine, ImageLoadError  # noqa: E402

ENGINE = ForensicEngine()
RNG = np.random.default_rng(7)


def scene(h=768, w=1024):
    """A smooth, natural-looking synthetic scene (no camera traces)."""
    base = ndimage.gaussian_filter(RNG.normal(0, 1, (-(-h // 8), -(-w // 8), 3)), (2, 2, 0))
    base = np.kron(base, np.ones((8, 8, 1)))[:h, :w]
    base = ndimage.gaussian_filter(base, (6, 6, 0))
    base = (base - base.min()) / (base.max() - base.min())
    yy, xx = np.mgrid[:h, :w]
    stripes = 0.15 * np.sin(xx / 17.0 + yy / 29.0)[..., None]
    return np.clip((base * 0.7 + stripes + 0.15) * 255, 0, 255).astype(np.float32)


def bayer_capture(arr, noise=2.0):
    """Simulate a camera: RGGB mosaic + sensor noise + bilinear demosaicing."""
    h, w, _ = arr.shape
    mask = np.zeros_like(arr)
    mask[0::2, 0::2, 0] = 1
    mask[0::2, 1::2, 1] = 1
    mask[1::2, 0::2, 1] = 1
    mask[1::2, 1::2, 2] = 1
    raw = (arr + RNG.normal(0, noise, arr.shape)) * mask
    kg = np.array([[0, 1, 0], [1, 4, 1], [0, 1, 0]]) / 4
    krb = np.array([[1, 2, 1], [2, 4, 2], [1, 2, 1]]) / 4
    out = np.stack([ndimage.convolve(raw[..., 0], krb), ndimage.convolve(raw[..., 1], kg),
                    ndimage.convolve(raw[..., 2], krb)], 2)
    return np.clip(out, 0, 255).astype(np.uint8)


def encode(arr, fmt="PNG", **kw):
    buf = io.BytesIO()
    Image.fromarray(np.asarray(arr).astype(np.uint8)).save(buf, fmt, **kw)
    return buf.getvalue()


def keys(report):
    return {e["key"] for e in report["evidence"]}


# --- provenance ---------------------------------------------------------------
def test_sd_parameters_png_is_ai():
    info = PngImagePlugin.PngInfo()
    info.add_text("parameters", "a castle\nNegative prompt: blurry\nSteps: 30, Sampler: DPM++ 2M, CFG scale: 7, Seed: 1")
    buf = io.BytesIO()
    Image.fromarray(bayer_capture(scene())).save(buf, "PNG", pnginfo=info)
    r = ENGINE.process(buf.getvalue())
    assert "generation_parameters" in keys(r)
    assert r["classification"] == "ai_generated"
    assert r["score"] < 10


def test_comfyui_workflow_is_ai():
    info = PngImagePlugin.PngInfo()
    info.add_text("prompt", json.dumps({"3": {"class_type": "KSampler", "inputs": {"seed": 5}}}))
    buf = io.BytesIO()
    Image.fromarray(scene().astype(np.uint8)).save(buf, "PNG", pnginfo=info)
    r = ENGINE.process(buf.getvalue())
    assert r["classification"] == "ai_generated"


def _with_xmp(jpeg_bytes, xmp):
    payload = b"http://ns.adobe.com/xap/1.0/\x00" + xmp.encode()
    seg = b"\xff\xe1" + (len(payload) + 2).to_bytes(2, "big") + payload
    return jpeg_bytes[:2] + seg + jpeg_bytes[2:]


def test_iptc_trained_algorithmic_media_is_ai():
    xmp = ('<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF><rdf:Description '
           'Iptc4xmpExt:DigitalSourceType="http://cv.iptc.org/newscodes/digitalsourcetype/trainedAlgorithmicMedia"/>'
           '</rdf:RDF></x:xmpmeta>')
    r = ENGINE.process(_with_xmp(encode(scene(), "JPEG", quality=92), xmp))
    assert "iptc_ai" in keys(r)
    assert r["classification"] == "ai_generated"


def test_iptc_composite_is_edit_not_pure_ai():
    xmp = ('<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF><rdf:Description '
           'Iptc4xmpExt:DigitalSourceType="http://cv.iptc.org/newscodes/digitalsourcetype/'
           'compositeWithTrainedAlgorithmicMedia"/></rdf:RDF></x:xmpmeta>')
    r = ENGINE.process(_with_xmp(encode(bayer_capture(scene()), "JPEG", quality=95), xmp))
    assert "iptc_ai_edit" in keys(r)
    assert "iptc_ai" not in keys(r)
    assert r["manipulation_probability"] > 0.5


def test_c2pa_ai_manifest_is_ai():
    jpeg_bytes = encode(scene(), "JPEG", quality=92)
    payload = b"JP\x00\x00\x00\x00\x00\x01jumbc2pa" + b"\x00" * 16 + b"claim_generator: ChatGPT c2pa.created trainedAlgorithmicMedia"
    seg = b"\xff\xeb" + (len(payload) + 2).to_bytes(2, "big") + payload
    r = ENGINE.process(jpeg_bytes[:2] + seg + jpeg_bytes[2:])
    assert "c2pa_ai" in keys(r)
    assert r["classification"] == "ai_generated"


def test_camera_exif_supports_authenticity():
    exif = Image.Exif()
    exif[0x010F] = "Canon"
    exif[0x0110] = "Canon EOS 5D Mark IV"
    ifd = exif.get_ifd(0x8769)
    ifd[0x829A] = 0.004
    ifd[0x829D] = 5.6
    ifd[0x8827] = 200
    ifd[0x920A] = 50.0
    ifd[0x9003] = "2024:05:01 10:00:00"
    buf = io.BytesIO()
    Image.fromarray(bayer_capture(scene())).save(buf, "JPEG", quality=95, exif=exif)
    with_exif = ENGINE.process(buf.getvalue())
    without = ENGINE.process(encode(np.asarray(Image.open(buf)), "JPEG", quality=95))
    assert "camera_exif" in keys(with_exif)
    assert with_exif["ai_probability"] < without["ai_probability"]


# --- pixel statistics -----------------------------------------------------------
def test_bayer_trace_detected_and_not_on_synthetic():
    cam = ENGINE.process(encode(bayer_capture(scene())))
    synth = ENGINE.process(encode(scene()))
    assert cam["modules"]["cfa"]["measurements"]["bayer_signature"] == "strong"
    assert synth["modules"]["cfa"]["measurements"]["bayer_signature"] == "absent"
    assert cam["ai_probability"] < synth["ai_probability"]


@pytest.mark.parametrize("transform", ["upscale", "jpeg420"])
def test_cfa_confounders_do_not_fake_camera(transform):
    s = scene(512, 512).astype(np.uint8)
    if transform == "upscale":
        data = encode(np.asarray(Image.fromarray(s).resize((1024, 1024), Image.BILINEAR)))
    else:
        data = encode(s, "JPEG", quality=85)
    r = ENGINE.process(data)
    assert r["modules"]["cfa"]["measurements"]["bayer_signature"] == "absent"


@pytest.mark.parametrize("fmt,kw", [("PNG", {}), ("JPEG", {"quality": 98})])
def test_spliced_region_raises_manipulation(fmt, kw):
    cam = bayer_capture(scene(), noise=3.0).astype(np.float32)
    clean = ENGINE.process(encode(cam, fmt, **kw))
    # Pasted content with its own noise but no Bayer mosaic (e.g. from a resized photo or a generator).
    cam[200:520, 300:700] = scene()[200:520, 300:700] + RNG.normal(0, 3.0, (320, 400, 3))
    r = ENGINE.process(encode(cam, fmt, **kw))
    assert "cfa_region_loss" in keys(r)
    assert "cfa_region_loss" not in keys(clean)
    assert r["manipulation_probability"] > clean["manipulation_probability"] + 0.2


# --- robustness / API -------------------------------------------------------------
@pytest.mark.parametrize("fmt", ["PNG", "JPEG"])
def test_no_module_errors(fmt):
    r = ENGINE.process(encode(bayer_capture(scene()), fmt))
    for name, mod in r["modules"].items():
        assert "analysis error" not in mod["note"], (name, mod["note"])
        assert mod["applicable"], name



def test_garbage_rejected():
    with pytest.raises(ImageLoadError):
        ENGINE.process(b"not an image at all")


def test_tiny_rejected():
    with pytest.raises(ImageLoadError):
        ENGINE.process(encode(np.zeros((20, 20, 3))))


@pytest.mark.parametrize("mode", ["L", "RGBA", "P", "I;16"])
def test_unusual_modes_supported(mode):
    arr = scene(300, 300).astype(np.uint8)
    im = Image.fromarray(arr)
    if mode == "I;16":
        im = Image.fromarray((np.asarray(im.convert("L"), np.uint16) * 257).astype(np.uint16))
    else:
        im = im.convert(mode)
    buf = io.BytesIO()
    im.save(buf, "PNG")
    r = ENGINE.process(buf.getvalue())
    assert 0 <= r["score"] <= 100


def test_api_contract():
    client = app.test_client()
    data = {"image": (io.BytesIO(encode(bayer_capture(scene()), "JPEG", quality=92)), "x.jpg"),
            "domain": "legal-evidence"}
    resp = client.post("/verify", data=data, content_type="multipart/form-data")
    assert resp.status_code == 200
    body = resp.get_json()
    for field in ("score", "risk_level", "signals", "verdict", "domain_insight", "classification",
                  "ai_probability", "manipulation_probability"):
        assert field in body
    for s in body["signals"]:
        assert s["severity"] in ("Low", "Medium", "High")


def test_api_errors_and_unknown_domain():
    client = app.test_client()
    assert client.post("/verify", data={}, content_type="multipart/form-data").status_code == 400
    bad = {"image": (io.BytesIO(b"garbage"), "x.png")}
    assert client.post("/verify", data=bad, content_type="multipart/form-data").status_code == 422
    ok = {"image": (io.BytesIO(encode(scene(300, 300))), "x.png"), "domain": "unknown-domain"}
    resp = client.post("/verify", data=ok, content_type="multipart/form-data")
    assert resp.status_code == 200 and resp.get_json()["domain_insight"]
