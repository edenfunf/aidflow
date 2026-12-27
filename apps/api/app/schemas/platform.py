from __future__ import annotations

import uuid
from datetime import datetime

from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.schemas.base import RequestModel
from app.utils.geo import TOWN_CENTROIDS, normalize_admin


class ClusterPolicyInput(RequestModel):
    required_unique_reporters: int | None = Field(default=None, ge=1, le=20)
    radius_meters: int | None = Field(default=None, ge=10, le=5000)
    time_window_minutes: int | None = Field(default=None, ge=1, le=10080)
    count_anonymous_reporters: bool | None = None


# identifiers the registry / hazard tables are looked up by: short, bounded lists
_Key = Annotated[str, Field(min_length=1, max_length=60)]
_Town = Annotated[str, Field(min_length=1, max_length=20)]
_CustomHazard = Annotated[str, Field(max_length=60)]
_MAX_KEYS = 100


class PlatformContact(RequestModel):
    """One line of the public 「緊急聯絡」 list."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(..., min_length=1, max_length=40)
    phone: str = Field(..., min_length=2, max_length=30, pattern=r"^[0-9+\-#*() ]+$")

    @field_validator("name")
    @classmethod
    def _plain_name(cls, v: str) -> str:
        v = " ".join(v.split())
        if not v or any(ord(c) < 32 or c in "<>" for c in v):
            raise ValueError("名稱含有不允許的字元")
        return v


class PlatformMapView(RequestModel):
    model_config = ConfigDict(extra="forbid")

    center: tuple[Annotated[float, Field(ge=-90, le=90)], Annotated[float, Field(ge=-180, le=180)]] = Field(
        ..., description="[緯度, 經度]")
    zoom: int = Field(default=10, ge=3, le=18)


class PublicOption(BaseModel):
    key: str
    label: str


class PublicCategory(PublicOption):
    default_severity: str


class PublicClusterPolicy(BaseModel):
    required_unique_reporters: int | None
    radius_meters: int | None
    time_window_minutes: int | None


class PublicPlatform(BaseModel):
    """Allowlist for anonymous access. Private configuration stays server-side."""
    id: uuid.UUID
    slug: str
    name: str
    status: str
    county: str | None
    towns: list[str]
    hazards: list[str]
    hazard_labels: list[str]
    primary_hazard: str | None
    report_categories: list[PublicCategory]
    reporter_roles: list[PublicOption]
    modules: list[str]
    layers: list[str]
    map: PlatformMapView
    cluster_policy: PublicClusterPolicy
    contacts: list[PlatformContact]
    published_at: datetime | None
    email_notifications: bool


class PublicPlatformDetail(PublicPlatform):
    # Simplified county outline, rings of [lon, lat]: the report form checks a
    # position against it on the device. None when there is no outline.
    county_boundary: list[list[tuple[float, float]]] | None = None


class PublicPlatformList(BaseModel):
    items: list[PublicPlatform]
    total: int


class PlatformConfigurationInput(RequestModel):
    """The only ``configuration`` keys a console client may set. Everything
    else in that document is managed by the server (demo markers, hazard
    labels, the LINE binding, the clustering policy — which has its own
    validated field) and an unknown key is refused, not stored."""

    model_config = ConfigDict(extra="forbid")

    map: PlatformMapView | None = None
    contacts: list[PlatformContact] | None = Field(default=None, max_length=10)
    case_prefix: str | None = Field(default=None, pattern=r"^[A-Za-z0-9]{1,6}$", description="案號前綴（英數 1–6 碼）")
    note: str | None = Field(default=None, max_length=500, description="內部備註")


class _RegionInput(RequestModel):
    """County and townships are choices from the official list that
    GET /v1/platforms/options offers (臺／台 both accepted), never free text."""

    county: str | None = Field(default=None, max_length=20)
    towns: list[_Town] = Field(default_factory=list, max_length=_MAX_KEYS)

    @model_validator(mode="after")
    def _known_region(self):
        county = normalize_admin(self.county)
        if county and county not in TOWN_CENTROIDS:
            raise ValueError("縣市不在清單內")
        known = TOWN_CENTROIDS[county] if county else {t for towns in TOWN_CENTROIDS.values() for t in towns}
        names = {normalize_admin(t) for t in known}
        if any(normalize_admin(t) not in names for t in self.towns):
            raise ValueError("鄉鎮市區不在清單內")
        return self


class PlatformCreate(_RegionInput):
    """A named disaster. Everything is validated against the registry; core
    modules and dependencies are always added. Modules / layers / categories
    left out are derived from the hazard types."""

    name: str = Field(..., min_length=1, max_length=120, description="災害名稱，例如「115 年 0903 豪雨」")
    brief: str | None = Field(default=None, max_length=4000)
    hazards: list[_Key] = Field(default_factory=list, max_length=_MAX_KEYS)
    custom_hazards: list[_CustomHazard] = Field(default_factory=list, max_length=10, description="自訂災害類型（文字），例如「森林火災」")
    modules: list[_Key] | None = Field(default=None, max_length=_MAX_KEYS)
    layers: list[_Key] | None = Field(default=None, max_length=_MAX_KEYS)
    report_categories: list[_Key] | None = Field(default=None, max_length=_MAX_KEYS)
    cluster_policy: ClusterPolicyInput | None = None
    configuration: PlatformConfigurationInput | None = None
    publish: bool = True
    # optional stable public slug (/p/{slug}); a suffix is added if it is taken
    slug: str | None = Field(default=None, max_length=80, pattern=r"^[a-z0-9][a-z0-9-]*$")


class PlatformItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    slug: str
    name: str
    county: str | None = None
    towns: list[str] = Field(default_factory=list)
    hazards: list[str] = Field(default_factory=list)
    hazard_labels: list[str] = Field(default_factory=list)
    primary_hazard: str
    status: str
    modules: list[str] = Field(default_factory=list)
    layers: list[str] = Field(default_factory=list)
    center_lat: float | None = None
    center_lon: float | None = None
    created_at: datetime
    published_at: datetime | None = None


class ModuleConfigItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    module_id: str
    module_type: str
    enabled: bool
    config: dict


class PlatformDetail(PlatformItem):
    brief: str | None = None
    scenario: dict
    configuration: dict
    module_configs: list[ModuleConfigItem] = Field(default_factory=list)
    public_url: str
    console_url: str
    embed_url: str = ""
    updated_at: datetime


class PlatformListResponse(BaseModel):
    items: list[PlatformItem]
    total: int


class PlatformPreviewRequest(_RegionInput):
    name: str = Field(default="", max_length=120)
    hazards: list[_Key] | None = Field(default=None, max_length=_MAX_KEYS, description="未提供時依災害名稱建議")
    custom_hazards: list[_CustomHazard] = Field(default_factory=list, max_length=10)


class PlatformStatusUpdate(RequestModel):
    status: str = Field(..., max_length=20, description="draft | published | archived")


class PlatformConfigUpdate(RequestModel):
    name: str | None = Field(default=None, max_length=120)
    cluster_policy: ClusterPolicyInput | None = None
    configuration: PlatformConfigurationInput | None = None
