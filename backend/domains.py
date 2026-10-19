"""Domain-specific interpretation of a forensic report.

The forensic verdict is domain-independent; each interpreter translates it
into the risk that matters for its use case and applies its own tolerance
(legal evidence demands far more certainty than a marketplace listing).
"""


def _top_signals(result, n=2):
    return [s["name"] for s in result.get("signals", [])[:n]]


def _because(result):
    names = _top_signals(result)
    return f" Key findings: {', '.join(names)}." if names else ""


class DomainInterpreter:
    def interpret(self, result):
        label = result["classification"]
        if label == "ai_generated":
            return ("This image shows strong signs of being AI-generated (estimated probability "
                    f"{result['ai_probability']:.0%})." + _because(result))
        if label == "manipulated":
            return "This image appears to be a real photo that has been edited or composited." + _because(result)
        if label == "authentic":
            return "No indicators of AI generation or manipulation were found."
        return "The available evidence is insufficient for a firm conclusion; treat the image with caution." + _because(result)


class FoodInterpreter(DomainInterpreter):
    def interpret(self, result):
        label = result["classification"]
        if label == "ai_generated":
            return ("This food imagery shows the statistical fingerprints of generative AI rather than a camera. "
                    "It likely misrepresents the actual dish served to customers." + _because(result))
        if label == "manipulated":
            return ("The food photo appears to be a real capture that was retouched or composited. Portion, "
                    "freshness or presentation may have been altered." + _because(result))
        if label == "authentic":
            return "The food imagery is consistent with an unedited photograph. No deceptive enhancements detected."
        return ("The food imagery could not be confidently verified. Request an additional photo taken "
                "directly in-app before resolving any complaint." + _because(result))


class NewsInterpreter(DomainInterpreter):
    def interpret(self, result):
        label = result["classification"]
        if label == "ai_generated":
            return ("HIGH MISINFORMATION RISK. This image is very likely synthetic and does not depict a real "
                    "event. Public dissemination is not recommended." + _because(result))
        if label == "manipulated":
            return ("Digital manipulation detected. The scene may have been staged or altered to shift public "
                    "perception; verify with the original source." + _because(result))
        if label == "authentic":
            return "No significant digital tampering detected. Image appears consistent with a real capture."
        return ("Authenticity could not be established. Corroborate with independent sources before "
                "publishing." + _because(result))


class LegalInterpreter(DomainInterpreter):
    def interpret(self, result):
        label = result["classification"]
        if label == "authentic" and result["confidence"] == "high" and result["score"] >= 90:
            return ("Forensic integrity consistent with an unaltered capture device. Preserve the original file "
                    f"(SHA-256 {result['image']['sha256'][:16]}...) to maintain chain of custody.")
        if label == "ai_generated":
            return ("NOT ADMISSIBLE AS PHOTOGRAPHIC EVIDENCE. The image shows strong indicators of synthetic "
                    "generation." + _because(result))
        if label == "manipulated":
            return ("COURT ADMISSIBILITY WARNING. Indicators of post-capture editing were found, which can "
                    "jeopardise chain-of-custody validity." + _because(result))
        return ("COURT ADMISSIBILITY WARNING. Integrity could not be established to an evidentiary standard. "
                "Obtain the original file directly from the capture device." + _because(result))


class MarketplaceInterpreter(DomainInterpreter):
    def interpret(self, result):
        label = result["classification"]
        if label == "ai_generated":
            return ("POTENTIAL MISREPRESENTATION. This product image appears to be AI-generated or rendered "
                    "rather than photographed, so the item may not exist as shown." + _because(result))
        if label == "manipulated":
            return ("The product photo shows signs of editing. Flaws, branding or condition may have been "
                    "altered." + _because(result))
        if label == "authentic":
            return "Product imagery appears to be a genuine photograph with no detected manipulation."
        return "Product imagery could not be fully verified; ask the seller for additional photos." + _because(result)


DOMAINS = {
    "food-delivery": FoodInterpreter,
    "fake-news": NewsInterpreter,
    "legal-evidence": LegalInterpreter,
    "online-marketplaces": MarketplaceInterpreter,
}


def get_interpreter(domain):
    return DOMAINS.get(domain, DomainInterpreter)()
