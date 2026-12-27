from __future__ import annotations

import re
from typing import ClassVar
from urllib.parse import urlsplit

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


_DEV_CORS_ORIGINS = (
    "http://localhost:3000,http://127.0.0.1:3000,"
    "http://localhost:3001,http://127.0.0.1:3001"
)


class Settings(BaseSettings):
    # No default on purpose: the connection string carries credentials, so it
    # must come from the environment (docker-compose / the managed host).
    DATABASE_URL: str

    # 密鑰、金鑰、權杖類的設定一律沒有內建值：未提供時為空字串（Field(default_factory=str)），
    # 代表「未設定」——對應功能停用，或在非開發環境拒絕啟動（見 startup_problems）。
    # 原始碼中不存在任何預設密碼或金鑰。

    # ── 登入與權限 ──────────────────────────────────────────────────────
    # true = 政府後台端點一律需要登入（正式環境必須開啟）。false 只供本機開發／
    # 自動化測試：未帶權杖的請求視為具備全部權限的「開發模式」使用者。
    AUTH_REQUIRED: bool = True
    # 簽發登入權杖用的密鑰。未設定時僅開發環境可用（啟動時以臨時密鑰代替，重啟即失效）；
    # ENVIRONMENT 非 development 時未設定會拒絕啟動。
    AUTH_SECRET: str = Field(default_factory=str)
    AUTH_TOKEN_HOURS: int = 12
    # 伺服器端閒置逾時（分鐘）：帳號超過這段時間沒有任何後台請求，先前簽發的權杖一律失效，
    # 需重新登入。與前端 30 分鐘無操作自動登出一致；複製出去的權杖也不能在無人使用時
    # 沿用到 AUTH_TOKEN_HOURS 期滿。0 = 關閉。
    AUTH_IDLE_MINUTES: int = 30
    # 連續登入失敗幾次後鎖定、鎖定幾分鐘
    AUTH_MAX_FAILED_ATTEMPTS: int = 5
    AUTH_LOCK_MINUTES: int = 15
    AUTH_MIN_PASSWORD_LENGTH: int = 10
    # true = 管理者建立或重設的密碼，使用者首次登入必須先變更。預設關閉，
    # 使用者可自行到「帳號設定」變更密碼。帳號一旦被標記為「須變更密碼」，伺服器端即強制：
    # 變更前除了查詢自己、變更密碼與登出，其餘端點一律回應 403（不只是前端導頁）。
    AUTH_FORCE_PASSWORD_CHANGE: bool = False
    # 首次啟動且資料庫沒有任何帳號時，以此建立系統管理者。密碼須符合密碼規則（不符合時
    # 不建立帳號並於啟動紀錄說明）；此帳號首次登入一律須先變更密碼。建立完成後請自主機
    # 環境變數移除 INITIAL_ADMIN_PASSWORD。
    INITIAL_ADMIN_USERNAME: str = "admin"
    INITIAL_ADMIN_PASSWORD: str | None = Field(default=None)

    # 通報者聯絡資料（稱呼、電話、Email）AES-256-GCM 加密保存的金鑰：32 bytes 的
    # URL-safe base64，或任一足夠長的隨機字串（例：openssl rand -hex 32）。
    # 未設定時僅開發環境可用（啟動時產生臨時金鑰，重啟後無法解密）；ENVIRONMENT 非
    # development 時未設定會拒絕啟動。務必妥善保管且不要更換，遺失將無法解密既有資料。
    DATA_ENCRYPTION_KEY: str = Field(default_factory=str)

    # ── 濫用防護：公開端寫入 API 的每 IP 頻率限制（次／分鐘） ──────────────
    RATE_LIMIT_ENABLED: bool = True
    RATE_LIMIT_REPORTS_PER_MINUTE: int = 10
    RATE_LIMIT_UPLOADS_PER_MINUTE: int = 30
    RATE_LIMIT_LOGIN_PER_MINUTE: int = 10
    RATE_LIMIT_LAYERS_PER_MINUTE: int = 60
    # 公開端查詢（現況、地圖、案件、通報列表、圖層狀態）與照片／雷達圖檔的每 IP 上限。
    # 刻意寬鬆：整個機關的電腦通常共用一個對外 IP（一個公開頁面每分鐘約 20 次查詢），
    # 這裡只擋單一來源每秒數十次以上的迴圈式濫用。0 = 不限制。
    RATE_LIMIT_PUBLIC_GET_PER_MINUTE: int = 3000
    RATE_LIMIT_MEDIA_PER_MINUTE: int = 6000
    # 單一平台每分鐘可受理的通報總數（不分來源）。預設 0 = 不限制：開啟後，
    # 大量來源的灌水攻擊會讓真正的民眾也收到 429，是否啟用由營運單位決定。
    RATE_LIMIT_REPORTS_PLATFORM_PER_MINUTE: int = 0
    # 反向代理後方時才可開啟：信任 X-Forwarded-For 的最後一個位址（最接近本服務的
    # 那一跳）。預設關閉，避免用戶端自行偽造標頭繞過頻率限制。
    TRUST_FORWARDED_FOR: bool = False

    # Comma-separated allowed CORS origins. A wildcard is never honoured: list
    # the front-end origins (the API uses bearer tokens, not cookies, and does
    # not send Access-Control-Allow-Credentials).
    CORS_ORIGINS: str = _DEV_CORS_ORIGINS

    APP_NAME: str = "AidFlow API"
    APP_VERSION: str = "1.0.0"
    # 未設定時視為正式環境（production）：啟動檢查、登入與金鑰要求全部生效。本機開發與
    # 自動化測試必須明確設定 development／test／local（docker-compose 與 tests/conftest
    # 已設定），避免少設一個變數就以開發模式對外提供服務。
    ENVIRONMENT: str = "production"
    PUBLIC_DEPLOYMENT: bool = False

    # Demo mode: enables the demo scenario seeder (/v1/demo/*). Off by default so
    # a production deployment cannot inject synthetic reports into a live platform.
    DEMO_MODE: bool = False
    # 示範情境下，生成出來的平台不累積：只保留最新 N 個（0 或負數 = 全部保留）。
    # 內建的南投示範平台永遠保留；有任何非示範通報或已綁定 LINE 的平台也永遠不會被
    # 自動整理刪除。整理只在建立新平台時進行，服務啟動時不會刪除任何平台。
    DEMO_KEEP_GENERATED: int = 1

    # ── Deterministic clustering defaults (per-platform policy overrides these).
    CLUSTER_REQUIRED_UNIQUE_REPORTERS: int = 2
    CLUSTER_RADIUS_METERS: int = 100
    CLUSTER_TIME_WINDOW_MINUTES: int = 60

    # ── Media storage for citizen photos (local filesystem abstraction).
    MEDIA_ROOT: str = "./media"
    MEDIA_MAX_BYTES: int = 8 * 1024 * 1024

    # ── 請求本文大小上限（在讀取／解析之前就拒絕，回應 413） ────────────────
    # 照片上傳路徑依 MEDIA_MAX_BYTES 計算，不受這兩個值影響。
    # 一般 JSON 請求與 LINE webhook：
    MAX_BODY_BYTES: int = 1024 * 1024
    # 免登入的 JSON 端點（/v1/public、/v1/auth）：一筆通報或登入只有幾 KB
    MAX_PUBLIC_BODY_BYTES: int = 64 * 1024

    # 公開端「現況」與「地圖」的行程內快取秒數（同一平台、同參數的重複查詢直接回覆；
    # 本服務有任何資料寫入時立即失效）。0 = 關閉。
    PUBLIC_CACHE_SECONDS: int = 10

    # Pepper for hashing reporter identities (device key / contact) into an
    # opaque reporter_key. Change per deployment.
    # 未設定時僅開發環境可用（啟動時產生臨時鹽）；正式環境未設定會拒絕啟動。
    REPORTER_HASH_SALT: str = Field(default_factory=str)

    # ── Official open-data connectors ───────────────────────────────────────
    # 中央氣象署 CWA open data (雨量站 O-A0002-001 / 天氣特報 W-C0033-001 /
    # 地震報告 E-A0015-001). Requires a free authorization key.
    CWA_API_KEY: str = Field(default_factory=str)
    CWA_API_BASE: str = "https://opendata.cwa.gov.tw/api/v1/rest/datastore"

    # 經濟部水利署 水利資料開放平台 (public, no key): 河川水位測站站況 +
    # 即時水位資料 (data.gov.tw 22227 / 25768).
    WRA_API_BASE: str = "https://opendata.wra.gov.tw/api/v2"
    WRA_STATION_DATASET: str = "c4acc691-7416-40ca-9464-292c0c00da92"
    WRA_WATER_LEVEL_DATASET: str = "73c4c3de-4045-4765-abeb-89f9f9cd5ff0"

    # 南投縣政府資料開放平台 (CKAN, public): DataStore resources.
    NANTOU_CKAN_BASE: str = "https://data.nantou.gov.tw/api/3/action"
    # 南投縣消防局各單位地圖 (消防單位點位，含經緯度)
    NANTOU_FIRE_STATION_RESOURCE: str = "46bb0e1d-78d1-4c6c-8a8f-4fc4e29fca36"

    # 內政部消防署 避難收容處所點位檔 (data.gov.tw 73242, no-auth CSV).
    MOI_SHELTER_CSV_URL: str = (
        "https://opdadm.moi.gov.tw/api/v1/no-auth/resource/api/dataset/"
        "ED6CF735-6C03-4573-A882-72C1BEC799CB/resource/"
        "54550E2F-4567-4C8F-BD2E-E54E9D0386B8/download"
    )

    # 中央氣象署 檔案 API（雷達整合回波透明圖層 O-A0058-005；同一把 CWA_API_KEY）
    CWA_FILE_API_BASE: str = "https://opendata.cwa.gov.tw/fileapi/v1/opendataapi"
    CWA_RADAR_DATASET: str = "O-A0058-005"
    # 文件記載之圖幅範圍 W,S,E,N（回應若帶座標則以回應為準）
    CWA_RADAR_BOUNDS: str = "115.0,17.75,126.5,29.25"
    CWA_RADAR_FRAMES: int = 8
    # 原圖為 3600×3600、涵蓋 115–126.5E：裁到台灣附近並縮圖後才送到瀏覽器
    # （否則每換一幀就要解碼並上傳一張約 50 MB 的貼圖）
    CWA_RADAR_CROP: str = "118.0,20.4,123.6,26.6"  # W,S,E,N
    CWA_RADAR_MAX_PX: int = 1400
    # 農村發展及水土保持署：土石流／大規模崩塌警戒（JSON）與年度圖資（SHP, data.gov.tw 176524/176526/176527）
    ARDSWC_ALERT_URL: str = "https://ls.ardswc.gov.tw/api/LandSlideAlertOpenData"
    ARDSWC_STREAM_SHP_URL: str = "https://data.moa.gov.tw/GetOpenDataFile.aspx?id=J71&FileType=SHP&RID=71084"
    ARDSWC_IMPACT_SHP_URL: str = "https://data.moa.gov.tw/OpenData/GetOpenDataFile.aspx?id=J73&FileType=SHP&RID=71085"
    ARDSWC_LANDSLIDE_SHP_URL: str = "https://data.moa.gov.tw/OpenData/GetOpenDataFile.aspx?id=J74&FileType=SHP&RID=66656"
    OFFICIAL_FILE_CACHE_DAYS: int = 7
    # 交通部 TDX（路況 CCTV 與路況消息）：會員中心申請的 client id / secret
    TDX_CLIENT_ID: str = ""
    TDX_CLIENT_SECRET: str = Field(default_factory=str)
    TDX_API_BASE: str = "https://tdx.transportdata.tw/api/basic"
    # 水利署 水庫基本資料 / 水庫水情資料（data.gov.tw 32726 / 45501）
    WRA_RESERVOIR_BASIC_DATASET: str = "708a43b0-24dc-40b7-9ed2-fca6a291e7ae"
    WRA_RESERVOIR_REALTIME_DATASET: str = "2be9044c-6e44-4856-aad5-dd108c2e6679"
    # 內政部戶政司 人口統計 datastore
    MOI_RIS_API_BASE: str = "https://www.ris.gov.tw/rs-opendata/api/v1/datastore"
    # 台電 計畫性工作停電（data.gov.tw 26144，每日 ZIP）
    TAIPOWER_OUTAGE_ZIP_URL: str = "https://service.taipower.com.tw/data/opendata/apply/file/d077004/001.zip"
    # NCDR 民生示警公開資料平台 (CAP). The feed requires platform membership;
    # set the CAP JSON/XML feed URL you are entitled to. Empty => unavailable.
    NCDR_CAP_FEED_URL: str = ""
    # Public Atom feed of debris-flow bulletins (no membership): used when
    # ARDSWC_ALERT_URL does not answer this host. Empty = no stand-in.
    NCDR_DEBRIS_FEED_URL: str = "https://alerts.ncdr.nat.gov.tw/RssAtomFeed.ashx?AlertType=9"

    # ── 對外連線（政府開放資料、LINE、EMIC）共同規則 ─────────────────────
    # 一律 https、憑證與主機名稱驗證；開發環境才允許連到本機的 http 模擬服務。
    # 只有開放資料的 GET 會跟隨轉址，且僅限同一主機與下列主機；來源若改由其他主機
    # 提供檔案，把該主機名稱（逗號分隔）列在 OUTBOUND_REDIRECT_HOSTS 即可，不必改程式。
    OUTBOUND_REDIRECT_HOSTS: str = ""
    # 雷達回波圖檔的位址來自氣象署回應內容（ProductURL），只會連到這裡列出的主機
    # （逗號分隔），以及 CWA_API_BASE／CWA_FILE_API_BASE 本身的主機；氣象署檔案 API
    # 轉址到這些主機時也會跟隨。
    CWA_RADAR_IMAGE_HOSTS: str = "cwaopendata.s3.ap-northeast-1.amazonaws.com"

    # Cache TTL for official layers (seconds) — keeps us polite to upstream.
    OFFICIAL_DATA_CACHE_SECONDS: int = 300
    # 快取過期後這段時間內仍先回舊資料、背景更新（使用者不必等政府 API）；
    # 超過就同步重抓，避免把過舊的官方資料當成現況。0 = 關閉。
    OFFICIAL_DATA_STALE_SECONDS: int = 900
    # 回應時間超過此毫秒數的請求寫入 log（追查「有時候慢」用）。0 = 關閉。
    SLOW_REQUEST_LOG_MS: int = 1000
    OFFICIAL_DATA_TIMEOUT_SECONDS: int = 12
    # 公開端圖層請求不在請求執行緒上等政府 API：沒有可用快取時最多等背景更新這麼多秒，
    # 等不到就先回「暫時無法取得」，下一次輪詢再取。
    OFFICIAL_DATA_PUBLIC_WAIT_SECONDS: float = 3.0

    # 對外公開網站基底（通知訊息裡的連結會用到）
    WEB_PUBLIC_BASE_URL: str = "http://localhost:3000"
    # 對外 API 基底（照片等公開檔案的完整網址，例如上報 EMIC 時附上照片連結）
    API_PUBLIC_BASE_URL: str = "http://localhost:8000"

    # ── LINE BOT：新通報推播至縣府 LINE 群組 ────────────────────────────
    # Messaging API 的 Channel access token；未設定時通知記錄為「模擬」。
    LINE_CHANNEL_ACCESS_TOKEN: str = Field(default_factory=str)
    # Channel secret：驗證 LINE webhook 簽章（群組綁定用）。未設定時 webhook 拒收。
    LINE_CHANNEL_SECRET: str = Field(default_factory=str)
    # 「新災情通報」推播節流（每個平台）：視窗內最多逐筆推播這麼多則，超過改為摘要
    # （每半個視窗最多一則「另有 n 筆」），避免灌水通報耗盡 LINE 每月訊息額度。
    # 待審核／民眾回報已處理等通知不受影響。0 = 不節流。
    LINE_NEW_REPORT_PUSH_LIMIT: int = 20
    LINE_NEW_REPORT_PUSH_WINDOW_SECONDS: int = 600
    # 綁定代碼有效分鐘數。群組綁定成功後代碼立即更換；個人訂閱在有效期間內可多人使用
    # 同一組代碼（主管把頁面上的代碼告知幾位承辦即可），逾期後由「LINE 通知」頁面自動
    # 顯示新代碼。
    LINE_BIND_CODE_MINUTES: int = 30
    # 同一個 LINE 帳號／群組一小時內可輸入錯誤代碼的次數，超過後不再回應
    LINE_BIND_MAX_FAILED_ATTEMPTS: int = 5
    # webhook 事件時間早於這個分鐘數即不處理（防止重送舊的已簽章請求）。0 = 不檢查。
    LINE_WEBHOOK_MAX_AGE_MINUTES: int = 10

    # ── Email：通報民眾的案件進度通知 ───────────────────────────────────
    # 兩種寄信方式擇一：RESEND_API_KEY（經 HTTPS 呼叫 Resend 寄信 API）或 SMTP_HOST
    # （SMTP 伺服器）。兩者都設定時使用 Resend；都未設定時通知記錄為「模擬」，不會真的寄出。
    # 部分雲端平台（例如 Railway 的 Hobby 方案）封鎖對外 SMTP 連線，這時請用 Resend。
    # 寄件人位址（SMTP_FROM）的網域須先在 Resend 完成網域驗證（DNS 紀錄）。
    RESEND_API_KEY: str = Field(default_factory=str)
    RESEND_API_URL: str = "https://api.resend.com/emails"
    SMTP_HOST: str = ""
    SMTP_PORT: int = 587
    SMTP_USERNAME: str = ""
    SMTP_PASSWORD: str = Field(default_factory=str)
    # 連線一律加密，沒有可關閉的設定：465 埠使用隱含 TLS，其餘埠一律 STARTTLS；
    # 郵件伺服器不支援時通知信記錄為「失敗」，不會改以未加密連線寄出。
    # SMTP_STARTTLS 已停用、不影響寄信行為；保留欄位只為了在仍設為 false 的部署啟動時提醒。
    SMTP_STARTTLS: bool = True
    # 寄件人與逾時秒數：SMTP 與 Resend 共用
    SMTP_FROM: str = "AidFlow 災情通報 <no-reply@localhost>"
    SMTP_TIMEOUT_SECONDS: int = 10
    # 同一個收件位址每小時／每日最多寄出的進度通知信數（通報時填寫的 Email 不經驗證，
    # 上限用來避免有人以他人位址大量通報、藉本系統寄信騷擾）。超過的通知記錄為「略過」。
    # 0 = 不限制。計數在行程記憶體內，服務重啟後歸零。
    EMAIL_MAX_PER_ADDRESS_PER_HOUR: int = 10
    EMAIL_MAX_PER_ADDRESS_PER_DAY: int = 30

    # ── EMIC（內政部消防署緊急應變管理資訊雲端服務系統）介接 ──────────────
    # 介接規格尚未由消防署提供。未設定 EMIC_SUBMIT_URL 時採「人工登錄」：承辦
    # 於 EMIC 建立案件後，回填 EMIC 案號與處理狀態。設定後系統會以 JSON POST
    # 將欄位對照（app/domain/emic.py）後的案件資料送至該端點。
    EMIC_SUBMIT_URL: str = ""
    EMIC_API_TOKEN: str = Field(default_factory=str)
    EMIC_TIMEOUT_SECONDS: int = 15

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    @field_validator("DATABASE_URL")
    @classmethod
    def _normalize_db_url(cls, v: str) -> str:
        """Managed Postgres hands out postgres:// URLs; SQLAlchemy needs the
        psycopg driver spelled out."""
        if v.startswith("postgres://"):
            return v.replace("postgres://", "postgresql+psycopg://", 1)
        if v.startswith("postgresql://"):
            return v.replace("postgresql://", "postgresql+psycopg://", 1)
        return v

    # every setting this service connects out to (see app/connectors/base.checked_url)
    OUTBOUND_URL_SETTINGS: ClassVar[tuple[str, ...]] = (
        "CWA_API_BASE", "CWA_FILE_API_BASE", "WRA_API_BASE", "NANTOU_CKAN_BASE", "MOI_SHELTER_CSV_URL",
        "ARDSWC_ALERT_URL", "ARDSWC_STREAM_SHP_URL", "ARDSWC_IMPACT_SHP_URL", "ARDSWC_LANDSLIDE_SHP_URL",
        "TDX_API_BASE", "MOI_RIS_API_BASE", "TAIPOWER_OUTAGE_ZIP_URL", "NCDR_CAP_FEED_URL", "NCDR_DEBRIS_FEED_URL", "EMIC_SUBMIT_URL",
        "RESEND_API_URL",
    )

    @property
    def is_development(self) -> bool:
        return self.ENVIRONMENT.strip().lower() in {"development", "test", "local"}

    def startup_problems(self) -> list[str]:
        """Settings that must never reach a non-development deployment."""
        if self.is_development and not self.PUBLIC_DEPLOYMENT:
            return []
        problems: list[str] = self.public_deployment_problems() if self.PUBLIC_DEPLOYMENT else []
        if not self.AUTH_SECRET.strip():
            problems.append("AUTH_SECRET 未設定（登入權杖簽章密鑰）")
        elif len(self.AUTH_SECRET.strip()) < 32:
            problems.append("AUTH_SECRET 長度不足 32 字元")
        if not self.DATA_ENCRYPTION_KEY.strip():
            problems.append("DATA_ENCRYPTION_KEY 未設定（通報者聯絡資料加密金鑰）")
        if not self.REPORTER_HASH_SALT.strip():
            problems.append("REPORTER_HASH_SALT 未設定（通報者去識別化雜湊鹽）")
        if not self.AUTH_REQUIRED:
            problems.append("AUTH_REQUIRED 為 false（後台端點將不需登入）")
        if self.cors_allow_all:
            problems.append("CORS_ORIGINS 為 *（請列出實際的前端網域）")
        return problems

    def public_deployment_problems(self) -> list[str]:
        """Strict checks for public deployments. Diagnostics never include values."""
        problems = []
        if self.ENVIRONMENT.strip().lower() != "production":
            problems.append("PUBLIC_DEPLOYMENT 需要 ENVIRONMENT=production")
        if self.DEMO_MODE:
            problems.append("公開服務須停用 DEMO_MODE")
        for name in ("AUTH_IDLE_MINUTES", "AUTH_LOCK_MINUTES", "MAX_BODY_BYTES", "MAX_PUBLIC_BODY_BYTES",
                     "MEDIA_MAX_BYTES", "RATE_LIMIT_LOGIN_PER_MINUTE", "RATE_LIMIT_REPORTS_PER_MINUTE",
                     "RATE_LIMIT_UPLOADS_PER_MINUTE", "RATE_LIMIT_PUBLIC_GET_PER_MINUTE",
                     "RATE_LIMIT_LAYERS_PER_MINUTE", "RATE_LIMIT_MEDIA_PER_MINUTE"):
            if getattr(self, name) <= 0:
                problems.append(f"{name} 必須大於零")
        if not self.RATE_LIMIT_ENABLED:
            problems.append("公開服務須開啟 RATE_LIMIT_ENABLED")
        if not 1 <= self.AUTH_TOKEN_HOURS <= 24 or not 1 <= self.AUTH_MAX_FAILED_ATTEMPTS <= 20:
            problems.append("請檢查 AUTH_TOKEN_HOURS 與 AUTH_MAX_FAILED_ATTEMPTS")
        if self.AUTH_MIN_PASSWORD_LENGTH < 10 or not self.AUTH_FORCE_PASSWORD_CHANGE:
            problems.append("請檢查 AUTH_MIN_PASSWORD_LENGTH 與 AUTH_FORCE_PASSWORD_CHANGE")
        keys = (self.AUTH_SECRET.strip(), self.DATA_ENCRYPTION_KEY.strip(), self.REPORTER_HASH_SALT.strip())
        if len(set(keys)) != 3 or len(keys[1]) < 32 or len(keys[2]) < 16:
            problems.append("AUTH_SECRET、DATA_ENCRYPTION_KEY、REPORTER_HASH_SALT 必須獨立且長度足夠")

        def https_origin(value: str) -> bool:
            if not re.fullmatch(r"https://[a-zA-Z0-9.-]+(?::[0-9]{1,5})?/?", value):
                return False
            try:
                parts = urlsplit(value)
                labels = (parts.hostname or "").split(".")
                return (len(labels) >= 2 and parts.port != 0 and not labels[-1].isdigit()
                        and labels[-1] != "localhost" and all(
                            re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label) for label in labels
                        ))
            except ValueError:
                return False

        for name in ("WEB_PUBLIC_BASE_URL", "API_PUBLIC_BASE_URL"):
            if not https_origin(getattr(self, name)):
                problems.append(f"{name} 須為 HTTPS 來源")
        if (self.WEB_PUBLIC_BASE_URL.rstrip("/") not in self.cors_origins_list
                or not all(map(https_origin, self.cors_origins_list))):
            problems.append("CORS_ORIGINS 須包含網站且僅允許 HTTPS 來源")
        return problems

    def startup_warnings(self) -> list[str]:
        """Settings that are legal but weaken a non-development deployment.

        Logged at start, never a refusal: values already in use by an existing
        deployment must keep booting, and several of these are deliberate
        operator choices."""
        if self.is_development:
            return []
        notes: list[str] = []
        if self.DEMO_MODE:
            notes.append("DEMO_MODE 為 true：示範資料端點（/v1/demo、帶入示範資料、整理生成平台）已啟用；"
                         "開始受理真實通報前請改為 false")
        if not self.RATE_LIMIT_ENABLED:
            notes.append("RATE_LIMIT_ENABLED 為 false：登入、通報與上傳的頻率限制全部停用")
        elif self.RATE_LIMIT_LOGIN_PER_MINUTE <= 0:
            notes.append("RATE_LIMIT_LOGIN_PER_MINUTE 小於等於 0：登入不受頻率限制")
        if not self.TRUST_FORWARDED_FOR:
            notes.append("TRUST_FORWARDED_FOR 為 false：若服務位於反向代理後方，所有使用者會共用同一個頻率限制額度")
        insecure = [o for o in self.cors_origins_list if not o.lower().startswith("https://")]
        if insecure:
            notes.append("CORS_ORIGINS 含非 https 來源：" + "、".join(insecure))
        for name in ("WEB_PUBLIC_BASE_URL", "API_PUBLIC_BASE_URL"):
            value = str(getattr(self, name)).strip().lower()
            if not value.startswith("https://"):
                notes.append(f"{name} 不是 https 網址（通知訊息中的連結會使用它）")
        not_https = [name for name in self.OUTBOUND_URL_SETTINGS
                     if str(getattr(self, name)).strip() and not str(getattr(self, name)).strip().lower().startswith("https://")]
        if not_https:
            notes.append("下列對外連線網址不是 https，對應的資料來源／上報將無法使用（本服務只以 https 對外連線）："
                         + "、".join(not_https))
        key, salt, secret = self.DATA_ENCRYPTION_KEY.strip(), self.REPORTER_HASH_SALT.strip(), self.AUTH_SECRET.strip()
        if key and len(key) < 32:
            notes.append("DATA_ENCRYPTION_KEY 長度不足 32 字元（既有資料以此金鑰加密，請勿直接更換；請規劃金鑰輪替）")
        if salt and len(salt) < 16:
            notes.append("REPORTER_HASH_SALT 長度不足 16 字元")
        if secret and secret in (key, salt):
            notes.append("AUTH_SECRET 與 DATA_ENCRYPTION_KEY／REPORTER_HASH_SALT 使用相同的值：各用途請使用不同的隨機值")
        if key and key == salt:
            notes.append("DATA_ENCRYPTION_KEY 與 REPORTER_HASH_SALT 使用相同的值")
        if self.AUTH_TOKEN_HOURS > 24:
            notes.append("AUTH_TOKEN_HOURS 超過 24 小時")
        if self.AUTH_IDLE_MINUTES <= 0:
            notes.append("AUTH_IDLE_MINUTES 小於等於 0：伺服器端閒置逾時已關閉")
        if self.AUTH_MAX_FAILED_ATTEMPTS <= 0 or self.AUTH_MAX_FAILED_ATTEMPTS > 20:
            notes.append("AUTH_MAX_FAILED_ATTEMPTS 不在 1–20 之間（登入失敗鎖定門檻）")
        if self.AUTH_LOCK_MINUTES <= 0:
            notes.append("AUTH_LOCK_MINUTES 小於等於 0：帳號鎖定實際上不會生效")
        if self.AUTH_MIN_PASSWORD_LENGTH < 10:
            notes.append("AUTH_MIN_PASSWORD_LENGTH 小於 10")
        if self.INITIAL_ADMIN_PASSWORD:
            notes.append("INITIAL_ADMIN_PASSWORD 仍設定在環境變數中：初始管理者建立後請自主機設定移除")
        if self.SMTP_HOST and self.SMTP_PORT != 465 and not self.SMTP_STARTTLS:
            notes.append("SMTP_STARTTLS 為 false，但此設定已停用：寄信一律使用 TLS（465 埠隱含 TLS，其餘埠 STARTTLS），"
                         "郵件伺服器若不支援，通知信會記錄為失敗")
        if (self.SMTP_HOST or self.RESEND_API_KEY) and "localhost" in self.SMTP_FROM:
            notes.append("SMTP_FROM 仍是預設的 no-reply@localhost")
        if self.SMTP_HOST and self.RESEND_API_KEY:
            notes.append("RESEND_API_KEY 與 SMTP_HOST 都已設定：通知信經 Resend 寄出，SMTP 設定不會使用")
        return notes

    @property
    def cors_origins_list(self) -> list[str]:
        """Explicit origins only. A ``*`` entry is dropped in every environment:
        there is no configuration that makes the API answer any origin."""
        listed = [o.strip().rstrip("/") for o in self.CORS_ORIGINS.split(",") if o.strip() and "*" not in o]
        if not listed and self.cors_allow_all and self.is_development:
            # a developer's old "CORS_ORIGINS=*" keeps the local front-end working
            listed = _DEV_CORS_ORIGINS.split(",")
        return listed

    @property
    def cors_allow_all(self) -> bool:
        """True when CORS_ORIGINS asks for a wildcard (refused at startup outside
        development, ignored with a warning in development)."""
        return any("*" in o for o in self.CORS_ORIGINS.split(","))

    @property
    def default_cluster_policy(self) -> dict:
        return {
            "required_unique_reporters": self.CLUSTER_REQUIRED_UNIQUE_REPORTERS,
            "radius_meters": self.CLUSTER_RADIUS_METERS,
            "time_window_minutes": self.CLUSTER_TIME_WINDOW_MINUTES,
            "count_anonymous_reporters": True,
        }


settings = Settings()
