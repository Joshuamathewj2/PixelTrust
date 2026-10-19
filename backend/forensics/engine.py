"""Forensic engine: runs every analyzer and fuses their evidence.

Fusion is a naive-Bayes sum of log-likelihood ratios on top of a prior, with
per-module caps so that several correlated weak cues from one analyzer cannot
masquerade as independent proof. Explicit provenance (C2PA, IPTC, generation
parameters) is uncapped because it is first-party evidence.
"""

import math
import time
import traceback

from . import cfa, jpeg, metadata, noise, spectral
from .calibration import (AI_THRESHOLD, AUTHENTIC_THRESHOLD, MODULE_CAPS, PRIOR_AI, PRIOR_MANIP,
                          UNKNOWN_PROVENANCE_AI_LOGIT)
from .evidence import ModuleResult
from .image_io import ImageLoadError, load_image

ENGINE_VERSION = "2.0.0"


def _sigmoid(x: float) -> float:
    return 1.0 / (1.0 + math.exp(-max(-40.0, min(40.0, x))))


def _capped(findings, attr, cap):
    total = sum(getattr(f, attr) for f in findings)
    if cap is None:
        return total
    return max(-cap, min(cap, total))


class ForensicEngine:
    def __init__(self):
        self.version = ENGINE_VERSION

    def _run(self, name, fn, *args) -> ModuleResult:
        try:
            return fn(*args)
        except Exception as exc:  # one failing detector must not sink the report
            r = ModuleResult(name, applicable=False, note=f"analysis error: {type(exc).__name__}: {exc}")
            r.measurements["traceback"] = traceback.format_exc(limit=3)
            return r

    def analyze_image(self, img):
        modules = {}
        modules["metadata"] = self._run("metadata", metadata.analyze, img)
        modules["jpeg"] = self._run("jpeg", jpeg.analyze, img)
        modules["cfa"] = self._run("cfa", cfa.analyze, img)
        modules["noise"] = self._run("noise", noise.analyze, img)
        modules["spectral"] = self._run("spectral", spectral.analyze, img)
        return modules

    def fuse(self, modules):
        ai_logit, manip_logit = PRIOR_AI, PRIOR_MANIP
        contributions = {}
        for name, mod in modules.items():
            cap = MODULE_CAPS.get(name)
            a = _capped(mod.findings, "ai", cap)
            m = _capped(mod.findings, "manip", cap)
            contributions[name] = {"ai": round(a, 3), "manipulation": round(m, 3)}
            ai_logit += a
            manip_logit += m
        return ai_logit, manip_logit, contributions

    def process(self, image_data: bytes, filename: str = None) -> dict:
        t0 = time.perf_counter()
        img = load_image(image_data)
        modules = self.analyze_image(img)
        ai_logit, manip_logit, contrib = self.fuse(modules)
        p_ai, p_manip = _sigmoid(ai_logit), _sigmoid(manip_logit)
        report = build_report(img, modules, p_ai, p_manip, ai_logit, manip_logit, contrib)
        report["processing_ms"] = round((time.perf_counter() - t0) * 1000, 1)
        report["engine_version"] = self.version
        if filename:
            report["image"]["filename"] = filename
        return report


def unknown_provenance(img, modules) -> bool:
    """Re-shared JPEG: no camera EXIF, no generator-native size, no explicit provenance."""
    meta = modules["metadata"].findings
    keys = {f.key for f in meta}
    return (img.is_jpeg and "camera_exif" not in keys and "generator_resolution" not in keys
            and sum(f.ai for f in meta) < 4.0)


def classify(p_ai: float, p_manip: float, ai_logit: float, evidence_mass: float, unknown: bool):
    ai_needed = UNKNOWN_PROVENANCE_AI_LOGIT if unknown else math.log(AI_THRESHOLD / (1 - AI_THRESHOLD))
    if ai_logit >= ai_needed and p_ai >= p_manip:
        label = "ai_generated"
    elif p_manip >= 0.5:
        label = "manipulated"
    elif p_ai <= AUTHENTIC_THRESHOLD and p_manip <= AUTHENTIC_THRESHOLD:
        label = "authentic"
    else:
        label = "inconclusive"
    top = max(p_ai, p_manip) if label in ("ai_generated", "manipulated") else (
        1 - max(p_ai, p_manip) if label == "authentic" else 1 - abs(p_ai - 0.5) * 2)
    if evidence_mass < 1.0 and label != "inconclusive":
        confidence = "low"
    elif top >= 0.95:
        confidence = "high"
    elif top >= 0.8:
        confidence = "medium"
    else:
        confidence = "low"
    return label, confidence


VERDICTS = {
    "authentic": ("Low Risk (Authentic)", "VERIFIED AUTHENTIC: NO SIGNS OF AI GENERATION OR MANIPULATION FOUND"),
    "inconclusive": ("Medium Risk (Inconclusive)", "CAUTION: EVIDENCE IS MIXED OR INSUFFICIENT FOR A FIRM VERDICT"),
    "manipulated": ("Medium Risk (Partially Manipulated)", "CAUTION: SIGNS OF LOCAL EDITING OR COMPOSITING DETECTED"),
    "ai_generated": ("High Risk (Likely AI-Generated / Fake)", "WARNING: IMAGE SHOWS STRONG SIGNS OF AI GENERATION"),
}


def build_report(img, modules, p_ai, p_manip, ai_logit, manip_logit, contrib):
    findings = [f for m in modules.values() for f in m.findings]
    evidence_mass = sum(f.weight for f in findings)
    unknown = unknown_provenance(img, modules)
    label, confidence = classify(p_ai, p_manip, ai_logit, evidence_mass, unknown)

    # Trust score: probability the image is an unedited capture.
    # Trust score = probability of an unedited capture, kept inside the band the
    # frontend uses for each verdict (>80 authentic, 51-80 caution, <=50 high risk).
    p_clean = (1 - p_ai) * (1 - p_manip)
    raw = 100 * p_clean
    if label == "authentic":
        score = max(81, raw)
    elif label == "ai_generated" or (label == "manipulated" and p_manip > 0.85):
        score = min(50, raw)
    elif label == "manipulated":
        score = min(65, max(51, raw))
    else:  # inconclusive: spread over the caution band
        score = 51 + 29 * p_clean
    score = int(round(score))

    risk, verdict = VERDICTS[label]
    if label == "manipulated" and p_manip > 0.85:
        risk = "High Risk (Manipulated)"
        verdict = "WARNING: STRONG EVIDENCE OF EDITING OR COMPOSITING"

    anomalies = sorted((f for f in findings if f.is_anomaly), key=lambda f: -max(f.ai, f.manip))
    markers = sorted((f for f in findings if not f.is_anomaly and (f.ai < 0 or f.manip < 0)),
                     key=lambda f: min(f.ai, f.manip))

    return {
        "score": score,
        "classification": label,
        "confidence": confidence,
        "ai_probability": round(p_ai, 4),
        "manipulation_probability": round(p_manip, 4),
        "risk_level": risk,
        "verdict": verdict,
        "summary": _summary(label, anomalies, markers, unknown, p_ai >= 0.5),
        "provenance_context": "reshared" if unknown else "direct",
        "signals": [{"name": f.title, "severity": f.severity, "description": f.description,
                     "module": f.module} for f in anomalies],
        "authenticity_markers": [{"name": f.title, "description": f.description, "module": f.module}
                                 for f in markers],
        "evidence": [f.to_dict() for f in sorted(findings, key=lambda f: -f.weight)],
        "log_odds": {"ai": round(ai_logit, 3), "manipulation": round(manip_logit, 3),
                     "by_module": contrib},
        "modules": {name: m.to_dict() for name, m in modules.items()},
        "image": {"format": img.format, "width": img.width, "height": img.height, "mode": img.mode,
                  "bytes": len(img.raw), "sha256": img.sha256, "frames": img.frames},
    }


def _summary(label, anomalies, markers, reshared=False, ai_leaning=False):
    if label == "ai_generated":
        lead = "The image is most likely AI-generated."
    elif label == "manipulated":
        lead = "The image appears to be a real capture that was edited or composited."
    elif label == "authentic":
        lead = "The image is consistent with an unedited camera capture."
    elif ai_leaning and reshared:
        lead = ("The image leans towards AI generation, but it has been re-shared (resized/recompressed without "
                "metadata), which can mimic synthetic statistics, so the evidence is not conclusive.")
    elif ai_leaning:
        lead = "The image leans towards AI generation, but not strongly enough for a firm verdict."
    else:
        lead = "The evidence is not strong enough for a firm verdict."
    parts = [lead]
    if anomalies:
        parts.append("Main concerns: " + "; ".join(f.title for f in anomalies[:3]) + ".")
    if markers:
        parts.append("Supporting authenticity: " + "; ".join(f.title for f in markers[:3]) + ".")
    return " ".join(parts)


# Backwards-compatible name used by the original API module.
AntigravityEngine = ForensicEngine

__all__ = ["ForensicEngine", "AntigravityEngine", "ImageLoadError", "ENGINE_VERSION"]
