"""Module contract for the AidFlow capability registry.

A *module* is a reusable, deterministic building block of a disaster
platform. The platform composer turns the hazards of a named disaster into a
Platform + PlatformModuleConfig rows, and the public portal / console render
whatever the platform has enabled.

Module types:
  - feature    — a capability surfaced in the UI (report form, timeline, …)
  - layer      — a map layer (citizen reports, clusters, official data …)
  - processor  — a deterministic engine that runs on the report pipeline
  - action     — an outbound side effect (LINE group, e-mail, EMIC)
  - connector  — an official open-data source feeding one or more layers
"""
from __future__ import annotations

from dataclasses import dataclass, field

from app.core.errors import DomainError

# the AidFlow domains
DOMAINS: dict[str, str] = {
    "reporting": "災情通報",
    "processing": "案件處理",
    "handling": "審核與處理",
    "visualization": "災情視覺化",
    "official_data": "官方資料",
    "notification": "通知推播",
    "privacy": "隱私保護",
    "public_transparency": "公開透明",
    "analytics": "統計分析",
}


@dataclass(frozen=True)
class ModuleSpec:
    id: str
    name: str
    description: str
    domain: str
    # feature | layer | processor | action | connector
    module_type: str = "feature"
    # where it shows: public and / or console
    surfaces: tuple[str, ...] = ("public", "console")
    # hazard keys this module is relevant for ("*" = every hazard)
    applicable_hazards: tuple[str, ...] = ("*",)
    # suggested by default for applicable hazards
    default_enabled: bool = True
    # core modules cannot be switched off — the platform would not function
    core: bool = False
    implemented: bool = True
    dependencies: tuple[str, ...] = ()
    # for layers: the layer key the frontend + feature service use
    layer_key: str | None = None
    # for official layers: the connector module id that feeds it
    source: str | None = None
    default_config: dict = field(default_factory=dict)

    def applies_to(self, hazards: list[str] | tuple[str, ...]) -> bool:
        if "*" in self.applicable_hazards:
            return True
        return any(h in self.applicable_hazards for h in hazards)


class ModuleNotFoundError(DomainError):
    def __init__(self, module_id: str) -> None:
        # the id is kept for callers; the message does not repeat the input
        super().__init__("Unknown module")
        self.module_id = module_id
