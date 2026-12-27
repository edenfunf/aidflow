# AidFlow 災情通報與處理平台

> ### 線上展示
>
> | | |
> |---|---|
> | **首頁**（選擇災害事件、我要通報） | <https://aidflow.tw> |
> | **民眾通報網站**（示範情境：南投縣豪雨） | <https://aidflow.tw/p/nantou-heavy-rain-demo> |
> | **嵌入地圖**（縣府網站 iframe 用） | <https://aidflow.tw/embed/nantou-heavy-rain-demo> |
> | **政府管理後台**（需登入） | <https://aidflow.tw/console> |
> | **API 健康檢查** | <https://api.aidflow.tw/v1/health> |
>
> 政府管理後台需帳號登入（見 [SECURITY_AND_LIMITATIONS.md](./SECURITY_AND_LIMITATIONS.md)）。線上服務以正式模式執行，不提供互動式 API 文件；API 合約見 [openapi/](./openapi/)。

民眾免登入通報，同地點多人回報自動成案，**承辦人員審核後分流**為「上報 EMIC」或「開放民眾協助處理」，處理進度公開於災情地圖。

```text
民眾通報（系統已設定寄信時，可選填 Email 接收進度）
  → 同地點通報聚合（距離／時間窗／相近類別，同一人重複不計）
  → LINE BOT 推播縣府群組
  → 待審核（依嚴重程度排序；也可人工成案）
       ├─ 上報 EMIC   → 於 EMIC 建案並填入 EMIC 案號（填了才算已上報）→ 處理狀態／處理單位 → 處理中 → 結案
       ├─ 民間可處理 → 協助者填寫姓名、電話並上傳處理前後照片 → 承辦確認 → 結案或退回補件
       ├─ 重複案件 → 併入鄰近主案，沿用主案進度並通知訂閱者
       └─ 不成案
  → 結案的災情自公開地圖撤除
  （審核後的案件，含已結案與不成案，可填寫原因「退回審核」重新選擇處理方式）
```

聚合、成案門檻、嚴重度分級與案件狀態機都是確定性程式，不經 AI；每一步寫入案件事件（公開時間軸）與 outbox（稽核紀錄）。

## 頁面一覽

| 路徑 | 用途 |
|---|---|
| `/` | 首頁：開放通報的災害事件、我要通報、政府人員登入 |
| `/p/{slug}` | 民眾端災情地圖：處理進度、可選資料圖層、醒目的「我要通報」 |
| `/p/{slug}/report` | 通報表單：類別、GPS／拖曳選點、確認鄰近同案、照片、描述、選填聯絡資料與進度通知 |
| `/p/{slug}/cases`、`/cases/{id}` | 全部災情與處理進度；民間可處理案件有「我來協助處理」 |
| `/embed/{slug}` | 精簡嵌入地圖，僅允許 `EMBED_ALLOWED_ORIGINS` 內的網站以 iframe 嵌入 |
| `/p/{slug}/wall` | 應變中心戰情牆（自動輪播） |
| `/unsubscribe` | 取消案件進度通知（通知信內連結） |
| `/login` | 政府管理後台登入 |
| `/console` | 災害平台清單（待審核、EMIC 處理中、民眾協助） |
| `/console/platforms/{id}` | 平台後台：嚴重程度分級卡、LINE 通知狀態、地圖＋審核／案件佇列、未成案通報、通知紀錄、成案規則 |
| `/console/platforms/{id}/cases/{caseId}` | 案件工作台：審核點、EMIC 登錄、民間處理確認、處理紀錄 |
| `/console/new` | 建立災害平台：輸入災害名稱、確認災害類型與縣市鄉鎮（系統管理者、業務主管） |
| `/console/users`、`/console/audit`、`/console/account` | 帳號管理、稽核紀錄、變更密碼 |

## 角色與權限

| 功能 | 民眾 | 承辦審核人員 | 業務主管 | 系統管理者 |
|---|:-:|:-:|:-:|:-:|
| 通報、看地圖、訂閱進度、協助處理 | ● | ● | ● | ● |
| 後台總覽與案件（唯讀） | — | ● | ● | ● |
| 審核分流、EMIC 登錄、處理紀錄、民間處理確認、人工成案 | — | ● | ● | — |
| 檢視通報者聯絡資料（留存查閱紀錄） | — | ● | ● | — |
| 建立／刪除平台、成案規則、LINE 群組與個人通知綁定、帳號管理 | — | — | ● | ● |
| 稽核紀錄查詢 | — | — | ● | ● |

業務主管為最高權限角色，持有全部權限（含帳號與角色指派）。

權限定義在 `apps/api/app/domain/permissions.py`，每支後台 API 逐一檢核。

## 快速啟動

需求：Docker 與 Docker Compose。

```bash
cp .env.example .env        # 至少填 POSTGRES_PASSWORD、AUTH_SECRET、INITIAL_ADMIN_PASSWORD；要載入示範資料再設 DEMO_MODE=true
docker compose up --build -d
# 開啟 http://localhost:3000/console，以 admin 與 INITIAL_ADMIN_PASSWORD 登入並變更密碼（首次登入必須），再載入示範資料：
read -rs ADMIN_PASSWORD; export ADMIN_PASSWORD      # 輸入變更後的新密碼
ADMIN_USERNAME=admin bash client/seed_demo.sh
```

- 首頁：<http://localhost:3000>
- 政府管理後台：<http://localhost:3000/console>（首次以 `INITIAL_ADMIN_USERNAME` 登入一律須先變更密碼，再到「帳號管理」建立承辦與主管帳號）
- API / Swagger：<http://localhost:8000/docs>（僅 `ENVIRONMENT=development` 提供）

`docker-compose.yml` 是本機開發用的設定：資料庫、API 與前端的連接埠都只綁在 `127.0.0.1`，同一網路上的其他機器連不到。
要對外提供服務請依 [docs/INSTALL.md](./docs/INSTALL.md) 安裝（加上 `docker-compose.prod.yml`、HTTPS 反向代理），不要直接把這份 compose 的連接埠開放出去。

API 啟動時自動執行 Alembic migration；資料庫沒有任何帳號時，以 `INITIAL_ADMIN_*` 建立第一位系統管理者
（密碼須至少 10 字元、含兩種字元類型，不符合時不建立帳號並在啟動紀錄說明；建立後請移除 `INITIAL_ADMIN_PASSWORD`）。
不經 docker compose 直接執行 API 時須設定 `ENVIRONMENT=development`：未設定時視為正式環境，缺少密鑰會拒絕啟動。

### Demo 路徑

1. 系統管理者到 `/console/new` 輸入「115 年 0903 豪雨」，確認災害類型（依名稱自動建議）與鄉鎮，建立平台。
2. 平台後台點「設定 LINE 群組通知」，依三步驟把 LINE 機器人加入群組並輸入「綁定 代碼」（代碼 30 分鐘內有效）。
3. 民眾在 `/p/{slug}/report` 送出「道路坍方」（已設定寄信方式時可勾選接收進度）；另一台裝置（本機啟動時改用另一個瀏覽器或無痕視窗）在附近送出同類通報 → 自動成案，LINE 群組收到「待審核」。
4. 承辦人員在「待審核」（依嚴重度排序）開啟案件 →「上報 EMIC」→ 在 EMIC 建案後回填案號、處理狀態與處理單位 →「處理完成・結案」。
5. 另一件路樹倒塌案 →「民間可處理」→ 民眾在案件頁「我來協助處理」填姓名與電話、上傳處理前後照片 → 承辦「確認通過・結案」，災情自地圖撤除。
6. 訂閱進度的民眾在每次狀態變更時收到 Email（未設定寄信方式時，通報表單不提供訂閱）。

### 通知與介接

| 管道 | 用途 | 設定 | 未設定時 |
|---|---|---|---|
| LINE Messaging API | 新通報／待審核／民眾回報已處理 → 縣府 LINE 群組與個人接收者 | `LINE_CHANNEL_ACCESS_TOKEN`、`LINE_CHANNEL_SECRET`（webhook `/v1/line/webhook`） | 不送出，記錄為「略過」（未綁定）或「模擬」 |
| Email（Resend 或 SMTP） | 案件進度通知訂閱的民眾，附取消連結 | `RESEND_API_KEY` 或 `SMTP_*` | 通報表單不提供 Email 與訂閱；已訂閱者記錄為「模擬」 |
| EMIC | 上報案件 | `EMIC_SUBMIT_URL`、`EMIC_API_TOKEN`；欄位對照見 `app/domain/emic.py`（暫定） | 人工登錄模式：承辦回填 EMIC 案號與狀態 |

所有通知寫入 `notification_logs`（收件者遮罩），後台「LINE 通知」分頁可查。

### 官方資料介接

| 來源 | 圖層 | 憑證 |
| --- | --- | --- |
| 經濟部水利署 水利資料開放平台 | 河川水情、水庫水情 | 無需 |
| 內政部消防署 避難收容處所點位檔 | 避難收容 | 無需 |
| 南投縣政府資料開放平台 CKAN | 消防單位 | 無需 |
| 中央氣象署 開放資料 | 雨量、官方警戒、雷達回波 | `CWA_API_KEY` |
| 農村發展及水土保持署 | 土石流潛勢溪流、大規模崩塌潛勢區（內建 115 年版備援）、紅黃警戒（NCDR 公開通報備援） | 無需 |
| 交通部 TDX | 路況 CCTV、路況消息 | `TDX_CLIENT_ID/SECRET` |
| 內政部戶政司、台電 | 人口分布、計畫停電 | 無需 |
| NCDR 民生示警（CAP） | 官方警戒 | `NCDR_CAP_FEED_URL` |

來源經 `Connector → Normalizer → GeoFeature` 統一格式；上游失敗時圖層回報 `unavailable`，不以假資料替代。民眾端可在「資料圖層」自行開關。

## API 概覽

| Method | Path | 說明 |
| --- | --- | --- |
| POST | `/v1/auth/login`、`/logout`、`/password`；GET `/v1/auth/me` | 登入、登出、變更密碼、目前使用者 |
| GET/POST/PATCH | `/v1/users`、`/v1/users/{id}` | 帳號管理（系統管理者、業務主管） |
| GET | `/v1/admin/audit` | 稽核紀錄（登入、帳號、個資查閱、設定、移除照片；`?kind=` 分類） |
| GET/POST | `/v1/platforms/options`、`/v1/platforms/preview`、`/v1/platforms` | 災害類型／縣市選項、依名稱預覽、建立平台 |
| GET/POST/PATCH | `/v1/platforms/{id}`、`/status`、`/overview`、`/map`、`/reports`（`?unlocated=true` 只列沒有定位的通報）、`/clusters`、`/layers`、`/audit`、`/notifications` | 平台後台 |
| DELETE | `/v1/platforms/{id}` | 永久刪除平台（須先下架；內建示範平台不可刪；權限 `manage_platforms`） |
| GET/PUT/DELETE/POST | `/v1/platforms/{id}/line`、`/line/code`、`/line/test`；DELETE `/line/users/{key}` | LINE 群組綁定、測試訊息、移除個人接收者 |
| GET | `/v1/platforms/{id}/cases?phase=all\|open\|pending\|active\|community\|done`、`/v1/cases/{id}` | 審核／案件佇列（`all` 含已結案，排除不成案與併案來源）、案件詳情 |
| POST | `/v1/cases/{id}/merge` | 待審核案件併入同平台的鄰近主案，本文傳入 `target_id` |
| POST | `/v1/cases/{id}/review` | 審核點：`emic`（人工登錄模式須附 `emic_case_no`）／`community`／`dismiss` |
| POST | `/v1/cases/{id}/reopen` | 退回審核：必填 `reason`（內部紀錄）；已結案、不成案也可退回 |
| POST | `/v1/cases/{id}/emic` | 登錄 EMIC 案號、處理狀態、處理單位，可改處理中／結案 |
| POST | `/v1/cases/{id}/community/confirm` | 確認民眾處理完成（通過結案／退回） |
| POST | `/v1/cases/{id}/transition`、`/updates`、`/photos` | 狀態轉換、處理紀錄、照片 |
| POST | `/v1/platforms/{id}/clusters/{cid}/promote`、`/v1/reports/{id}/locate`、`/v1/reports/{id}/reject` | 人工成案、替沒有定位的通報補位置（本文 `lat`、`lon`）、排除通報（原因以 JSON 本文 `note` 傳送） |
| GET/DELETE | `/v1/photos/{id}/file`、`/v1/photos/{id}` | 以登入身分讀取照片（含已不公開者）、永久移除照片 |
| GET | `/v1/public/platforms/{slug}`、`/situation`、`/map`、`/cases`、`/cases/{id}`、`/reports`、`/layers/{layer}` | 公開端（去識別化；結案案件不在地圖上） |
| POST | `/v1/public/platforms/{slug}/nearby` | 以概略位置及類別查詢鄰近災情，通報可附 `confirmed_cluster_id` |
| POST | `/v1/public/platforms/{slug}/reports`、`/v1/public/reports/{id}/photos` | 民眾通報與照片（每 IP 頻率限制；照片須附通報回應中的 `X-Upload-Token`） |
| POST | `/v1/public/platforms/{slug}/cases/{id}/community-report` | 民眾回報已協助處理，必填 `helper_name`、`helper_contact`、處理前照片 `before` 與處理後照片 `files` |
| POST | `/v1/public/unsubscribe` | 取消進度通知 |
| POST | `/v1/line/webhook` | LINE webhook（簽章驗證，群組與個人綁定） |

完整合約見 Swagger（`/docs`）或 [openapi/](./openapi/)；交換格式見 [schemas/](./schemas/)。

## 目錄結構

```text
apps/
├── api/                            FastAPI
│   ├── app/domain/                 純規則：災情類別、災害分類、案件狀態機、角色權限、EMIC 欄位對照
│   ├── app/core/                   設定、身分驗證與權限檢核
│   ├── app/modules/                模組註冊表、情境組合
│   ├── app/services/               composer、clustering、case（審核／EMIC／民間處理）、auth、notification、
│   │                               line 綁定、privacy、official data、media（去除 EXIF）、demo seed
│   ├── app/connectors/             官方資料 + line / mailer / emic
│   ├── app/routers/                public / auth / platforms / cases / modules / demo / line
│   ├── alembic/versions/           …0014 審核分流、帳號、通知紀錄、LINE 群組；移除派遣
│   └── tests/                      規則、聚類、隱私、權限、審核流程、LINE、demo 一致性
└── web/                            Next.js + Tailwind + MapLibre GL
    ├── app/p/[slug]/               民眾通報網站
    ├── app/embed/[slug]/           嵌入地圖
    ├── app/console/                政府管理後台
    └── components/                 TerrainMap、portal/Hud、console/LinePanel、CaseTimeline…
```

## 測試

```bash
bash scripts/api_tests.sh              # 後端 pytest（＝make test；需先 docker compose up -d --build db api。
                                       # 執行期映像不含測試與 pytest，腳本會把測試複製進 api 容器後執行）
python scripts/validate_schemas.py     # JSON Schema 與範例
cd apps/web && npm ci && npm test && npx tsc --noEmit && npm run build   # npm test 需 Node 22.18 以上
```

每次 push 與 pull request 都會由 GitHub Actions（[.github/workflows/ci.yml](./.github/workflows/ci.yml)）執行上述項目。

## 部署

- **自有伺服器與網域**：[docs/INSTALL.md](./docs/INSTALL.md)（Docker Compose＋TLS 反向代理：設定、帳號、備份、升級）。
- Zeabur 代管平台：[DEPLOY_ZEABUR.md](./DEPLOY_ZEABUR.md)（PostgreSQL＋API＋前端）。

## 安全性問題回報

發現弱點請依 [SECURITY.md](./SECURITY.md) 私下回報，不要開公開 issue。

## 資料倫理與限制

見 [SECURITY_AND_LIMITATIONS.md](./SECURITY_AND_LIMITATIONS.md)。本系統為政府災害應變的輔助工具，公開資訊以各主管機關正式公告為準。

## 公開前檢查

請閱讀 [公開部署與原始碼檢查](docs/RELEASE.md)。公開服務與發布程式碼各自有獨立的驗收步驟。

## 授權

MIT，見 [LICENSE](./LICENSE)。
