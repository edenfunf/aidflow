from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

import re

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.schemas.base import RequestModel

Severity = Literal["low", "medium", "high", "critical"]

_EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[^@\s]+\.[^@\s]{2,}$")


class NearbyRequest(RequestModel):
    lat: float = Field(ge=-90, le=90)
    lon: float = Field(ge=-180, le=180)
    category: str = Field(min_length=1, max_length=40)


class LocateRequest(RequestModel):
    """The position an officer found out for a report sent without one."""
    lat: float = Field(ge=-90, le=90)
    lon: float = Field(ge=-180, le=180)


class NearbyItem(BaseModel):
    cluster_id: uuid.UUID
    case_id: uuid.UUID | None
    category_label: str
    town: str | None
    status_label: str
    last_reported_at: datetime
    photos: list[str] = Field(max_length=3)


class NearbyResponse(BaseModel):
    items: list[NearbyItem] = Field(max_length=5)
    radius_m: int


class ReportCreate(RequestModel):
    """Citizen report. lat/lon are optional but must come together; reports
    without coordinates are stored but never clustered."""

    category: str = Field(..., min_length=1, max_length=40, description="災情類別（需在平台啟用的類別內）")
    description: str | None = Field(default=None, max_length=2000, description="簡單描述（選填）")
    severity: Severity | None = Field(default=None, description="回報者認知的嚴重度（選填）")
    lat: float | None = Field(default=None, ge=-90, le=90)
    lon: float | None = Field(default=None, ge=-180, le=180)
    address: str | None = Field(default=None, max_length=300, description="地點描述（內部使用，公開時遮罩）")
    town: str | None = Field(default=None, max_length=50)
    reporter_role: str = Field(default="citizen", max_length=40, description="citizen / village_chief / disaster_officer / volunteer / community_org")
    reporter_name: str | None = Field(default=None, max_length=100, description="PII，僅內部")
    reporter_contact: str | None = Field(default=None, max_length=100, description="電話（選填）。PII，僅內部")
    reporter_email: str | None = Field(default=None, max_length=254, description="Email（選填，接收進度通知用）。PII，僅內部")
    notify_opt_in: bool = Field(default=False, description="是否接收案件處理進度通知（需填 Email）")
    confirmed_cluster_id: uuid.UUID | None = Field(default=None, description="民眾確認為同一災點")
    client_key: str | None = Field(
        default=None, max_length=128,
        description="前端產生的裝置識別，用於計算不同回報者；只儲存雜湊",
    )

    @field_validator("reporter_name", "reporter_contact", "reporter_email", "description", "address", mode="before")
    @classmethod
    def _blank_to_none(cls, v):
        if isinstance(v, str):
            v = v.strip()
            return v or None
        return v

    @field_validator("reporter_email")
    @classmethod
    def _email_shape(cls, v: str | None) -> str | None:
        if v is None:
            return v
        if not _EMAIL_RE.match(v):
            raise ValueError("Email 格式不正確")
        return v.lower()

    @model_validator(mode="after")
    def _coords_paired(self) -> ReportCreate:
        if (self.lat is None) != (self.lon is None):
            raise ValueError("lat and lon must be provided together")
        if self.confirmed_cluster_id and self.lat is None:
            raise ValueError("確認鄰近通報須提供災害位置")
        if self.notify_opt_in and not self.reporter_email:
            raise ValueError("接收進度通知需填寫 Email")
        return self

    model_config = {
        "extra": "forbid",
        "json_schema_extra": {
            "example": {
                "category": "road_collapse",
                "description": "台14甲線往清境方向路基掏空，單線無法通行",
                "lat": 24.0235,
                "lon": 121.1572,
                "address": "南投縣仁愛鄉台14甲線 18K",
                "reporter_role": "village_chief",
                "reporter_contact": "0900000000",
                "client_key": "example-device-id",
            }
        }
    }


class ReportCreateResponse(BaseModel):
    report_id: uuid.UUID
    status: str
    cluster_id: uuid.UUID | None = None
    case_id: uuid.UUID | None = None
    case_number: str | None = None
    case_created: bool = False
    unique_reporters: int = 0
    required_unique_reporters: int
    notify_opt_in: bool = Field(default=False, description="處理進度會寄到通報者留下的 Email（已訂閱，且系統已設定寄信）")
    message: str
    upload_token: str | None = Field(
        default=None,
        description="補傳此通報照片的憑證：POST /v1/public/reports/{report_id}/photos 時放在 X-Upload-Token 標頭；24 小時內有效，只回傳這一次",
    )


class ReportPublic(BaseModel):
    """No PII; coarse location; redacted text."""

    report_id: str
    category: str
    severity: str
    status: str
    town: str | None = None
    location_label: str | None = None
    description: str | None = None
    reporter_role: str
    photo_count: int
    case_id: str | None = None
    cluster_id: str | None = None
    created_at: str | None = None
    lat: float | None = None
    lon: float | None = None


class ReportInternal(BaseModel):
    """Government view — includes PII; login required, and the PII fields are
    filled only for a role with view_pii."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    platform_id: uuid.UUID
    category: str
    description: str | None = None
    severity: str
    triage_severity: str
    lat: float | None = None
    lon: float | None = None
    town: str | None = None
    address: str | None = None
    reporter_role: str
    # PII — only present for roles holding view_pii
    reporter_name: str | None = None
    reporter_contact: str | None = None
    reporter_email: str | None = None
    pii_hidden: bool = False
    notify_opt_in: bool = False
    has_identity: bool = False
    status: str
    cluster_id: uuid.UUID | None = None
    case_id: uuid.UUID | None = None
    photo_count: int
    source: str
    created_at: datetime
    updated_at: datetime


class ReportListResponse(BaseModel):
    items: list[ReportInternal]
    total: int
    limit: int
    offset: int


class PublicReportListResponse(BaseModel):
    items: list[ReportPublic]
    total: int


class PhotoItem(BaseModel):
    id: uuid.UUID
    report_id: uuid.UUID | None = None
    case_id: uuid.UUID | None = None
    kind: str
    source: str
    content_type: str
    size_bytes: int
    caption: str | None = None
    url: str = Field(description="公開網址（免登入）；public 為 false 時回應 404")
    public: bool = Field(default=True, description="公開網址目前是否可讀取（平台已發布、通報未被標記不可信、案件未判定不成案）")
    staff_url: str | None = Field(default=None, description="需登入的檔案網址（僅後台回應提供）；public 為 false 時後台以此讀取")
    created_at: datetime
