"""Engine registry."""
from __future__ import annotations

from backend.engines.accessibility_insights import AccessibilityInsightsEngine
from backend.engines.axe_core import AxeCoreEngine
from backend.engines.base import BaseEngine
from backend.engines.ibm_accessibility import IBMAccessibilityEngine
from backend.engines.lighthouse import LighthouseEngine
from backend.engines.pa11y import Pa11yEngine
from backend.engines.sa11y import Sa11yEngine
from backend.engines.siteimprove_alfa import SiteimproveAlfaEngine

ENGINE_CLASSES: dict[str, type[BaseEngine]] = {
    "axe_core": AxeCoreEngine,
    "ibm_accessibility": IBMAccessibilityEngine,
    "siteimprove_alfa": SiteimproveAlfaEngine,
    "pa11y": Pa11yEngine,
    "sa11y": Sa11yEngine,
    "lighthouse": LighthouseEngine,
    "accessibility_insights": AccessibilityInsightsEngine,
}


def create_engine(name: str) -> BaseEngine:
    return ENGINE_CLASSES[name]()


def engine_metadata() -> list[dict]:
    return [
        {
            "name": cls.name,
            "display_name": cls.display_name,
            "repository": cls.repository,
            "license": cls.license,
            "execution_mode": cls.execution_mode,
            "limitations": cls.limitations,
        }
        for cls in ENGINE_CLASSES.values()
    ]
