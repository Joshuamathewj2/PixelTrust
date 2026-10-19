"""Evidence primitives shared by every analyzer.

Each finding carries signed log-likelihood-ratio (natural log) contributions
for two hypotheses:

* ``ai``    - the image was synthesised by a generative model
* ``manip`` - a real capture was locally edited / composited

Positive values support the hypothesis, negative values count against it.
The engine sums the contributions on top of a prior, which keeps the final
score explainable: every point of the score traces back to a named finding.
"""

from dataclasses import dataclass, field


@dataclass
class Finding:
    key: str
    title: str
    description: str
    ai: float = 0.0
    manip: float = 0.0
    module: str = ""

    @property
    def weight(self) -> float:
        return max(abs(self.ai), abs(self.manip))

    @property
    def is_anomaly(self) -> bool:
        return self.ai > 0 or self.manip > 0

    @property
    def severity(self) -> str:
        w = max(self.ai, self.manip)
        if w >= 2.5:
            return "High"
        if w >= 1.0:
            return "Medium"
        return "Low"

    def to_dict(self) -> dict:
        return {
            "key": self.key,
            "name": self.title,
            "description": self.description,
            "severity": self.severity if self.is_anomaly else "Info",
            "module": self.module,
            "ai_evidence": round(self.ai, 3),
            "manipulation_evidence": round(self.manip, 3),
        }


@dataclass
class ModuleResult:
    name: str
    applicable: bool = True
    measurements: dict = field(default_factory=dict)
    findings: list = field(default_factory=list)
    note: str = ""

    def add(self, finding: Finding):
        finding.module = self.name
        self.findings.append(finding)

    def to_dict(self) -> dict:
        return {
            "applicable": self.applicable,
            "note": self.note,
            "measurements": _round(self.measurements),
            "findings": [f.key for f in self.findings],
        }


def _round(value):
    if isinstance(value, float):
        return round(value, 4)
    if isinstance(value, dict):
        return {k: _round(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_round(v) for v in value]
    if hasattr(value, "item"):  # numpy scalar
        return _round(value.item())
    return value
