"""Conservative interpretation of explicit initial directives in CPIC source text."""
import re

from evaluation.metrics.clinical_metrics import classify_cpic_action

_START_STANDARD = re.compile(
    r"^(?:initiate|start) (?:therapy )?(?:with|at) (?:the )?(?:recommended|standard) starting dose\b",
    re.IGNORECASE,
)
_FOLLOW_UP = re.compile(r"(?:^|(?<=[.;]))\s*if (?:the )?patient does not adequately respond\b", re.IGNORECASE)


def classify_primary_action(text: str) -> str:
    """Keep an explicit initial recommendation ahead of the named later contingency."""
    body = re.sub(r"^\[[^\]]+\]\s*", "", text.strip())
    body = " ".join(body.split())
    contingency = _FOLLOW_UP.search(body)
    if contingency:
        initial = body[:contingency.start()].strip().rstrip(".;").strip()
        if _START_STANDARD.fullmatch(initial):
            return "standard"
    return classify_cpic_action(body)
