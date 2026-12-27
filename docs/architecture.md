# AidFlow — 系統架構

## 1. 總覽

```mermaid
flowchart TD
  N["系統管理者輸入災害名稱<br/>+ 確認災害類型／縣市鄉鎮"] --> X["Deterministic Composer<br/>hazards → 通報類別 / 圖層 / 模組"]
  X --> PL["Platform + PlatformModuleConfig"]
  PL --> PUB["民眾通報網站 /p/{slug}（免登入）"]
  PL --> EMB["嵌入地圖 /embed/{slug}"]
  PL --> CON["政府管理後台 /console（登入＋角色）"]
  PUB -->|"POST reports（可訂閱進度）"| R["Report"]
  R --> C["Geo Cluster Engine<br/>距離 / 時間窗 / 相近類別 / unique reporter"]
  C -->|"新地點"| L1["LINE 群組：新通報"]
  C -->|"≥ threshold 或人工成案"| PR["IncidentCase：pending_review"]
  PR --> L2["LINE 群組：待審核"]
  CON -->|"審核點"| D{"上報 EMIC／民間可處理／不成案"}
  D --> E["reported_emic → emic_processing → closed<br/>（EMIC 案號／狀態／處理單位）"]
  D --> CM["community_open → community_submitted → closed<br/>（協助者填寫姓名與電話、上傳處理前後照片，承辦確認）"]
  D --> DS["dismissed"]
  D --> MG["merged → 以主案追蹤進度"]
  PR & E & CM --> TL["CaseEvent（公開時間軸）"]
  TL --> M["訂閱民眾 Email 進度通知"]
  R & C & PR & E & CM & PL --> O["EventOutbox（稽核）"]
  OD["官方 API<br/>WRA / MOI / 南投 CKAN / CWA / ARDSWC / TDX"] --> CN["Connector → Normalizer → GeoFeature"] --> PUB & CON
```

三個容器（Docker Compose）：`db`（PostgreSQL 16）、`api`（FastAPI，含 media volume）、`web`（Next.js）。

## 2. 後端分層

```text
apps/api/app/
├── domain/      純規則，無 I/O：categories、hazards、case_states（enum + transitions + tracks）、
│                permissions（角色 → 權限）、emic（EMIC 暫定欄位對照）
├── core/        config（環境變數）、security（Bearer 權杖 → Principal、require(perm)）、
│                http_edge（本文上限、安全標頭）、errors（可對外顯示的錯誤）
├── modules/     ModuleSpec / registry / aidflow_modules / scenarios（compose_profile）
├── services/    platform_service（composer）、report_service、cluster_service、case_service（審核／EMIC／民間處理）、
│                auth_service、notification_service、line_service、privacy_service、situation_service、
│                official_data_service、media_service、demo_seed_service、outbox_service
├── connectors/  官方資料（nantou_open_data、moi_shelters、moi_population、wra、cwa、ncdr、ardswc、tdx、taipower）
│                ＋ 對外管道 line（群組推播／webhook 簽章）、mailer（Resend HTTPS API 或 SMTP）、emic
├── routers/     public（開放）、auth（登入／帳號／稽核）、platforms、cases、modules、demo、line（webhook）
├── schemas/     Pydantic 合約
└── db/          SQLAlchemy models；alembic/ migrations
```

- routers 只做 HTTP、權限檢核（`Depends(require(Perm.…))`）與錯誤對應；services 擁有交易邊界；domain 與 connectors 的 normalizer 可離線單元測試。
- 系統不呼叫任何 LLM。平台建立時「依災害名稱建議災害類型」為關鍵字規則（`hazards.detect_hazards`），由人確認。
- 通知永遠在交易 commit **之後**才送（`case_service.after_commit`、`report_service._notify_after_intake`），不會通知一個已回滾的變更。

## 3. 資料模型

| 表 | 用途 |
| --- | --- |
| `platforms` | 一場災害一個平台：slug、名稱（災害名稱）、county/towns、hazards、scenario 快照、modules、layers、configuration（cluster_policy、map、line_group_id、line_bind_code）、status |
| `platform_module_configs` | 每平台的模組啟用與設定（`two_report_trigger` 存成案規則） |
| `reports` | 民眾通報；`reporter_key` 為加鹽雜湊；選填 `reporter_name`／`reporter_contact`（電話）／`reporter_email`，三欄以 AES-256-GCM 加密保存（`app/db/crypto.py`，0015 將既有資料加密）；`notify_opt_in` 與取消用的 `notify_token` |
| `report_clusters` | 同災點通報聚類：centroid、report_count、unique_reporter_count、status（open/promoted/closed/dismissed） |
| `incident_cases` | 案件；`status` 為 `CaseStatus`；`track`（emic/community）；審核 `reviewed_by/at`；EMIC `emic_case_no`、`emic_status`、`emic_channel`（manual/api）、`emic_reported_at/synced_at`；`assigned_unit`（EMIC 處理單位）；`community_submitted_at`；`closed_at` |
| `case_events` | 案件歷史；`public=true` 的列構成公開時間軸 |
| `report_photos` | 照片 metadata（bytes 在 MEDIA_ROOT，已去除 EXIF）；kind = scene/before/after，source = citizen/agency |
| `users` | 政府人員帳號：Argon2 雜湊、role、active、failed_attempts／locked_until、token_version、must_change_password |
| `notification_logs` | LINE／Email 通知紀錄：kind、遮罩後收件者、sent/simulated/failed/skipped |
| `line_groups` | LINE 機器人加入過的群組與綁定的平台 |
| `event_outbox` | 交易型 outbox，所有領域與安全事件（稽核） |

Migrations：`0010` 建立核心表；`0011` 移除 ResQLink 專屬表；`0012` 調整案號唯一性；`0013` 派遣／車輛（已由 `0014` 移除）；`0014_review_emic_auth` 把舊狀態對應到新流程（曾派工的案件視為 EMIC 軌道）、新增上述欄位與表、刪除 `case_assignments`／`responder_units`／`vehicle_positions`（downgrade 可重建）。

## 4. 同地點多人回報成案（deterministic）

```text
report(lat, lon, category, reporter_key, created_at)
  → bbox 預篩 open/promoted clusters（同平台）
  → pick_cluster: 相近類別 ∧ last_reported_at 在 time_window 內 ∧ haversine ≤ radius，取最近
  → 無 → 開新 cluster（commit 後推播 LINE「新通報」）
  → 重算 centroid / report_count / unique_reporter_count（同 reporter_key 只計一次）
  → cluster.case_id 為空 ∧ unique ≥ required → create_case_from_cluster（status pending_review；推播「待審核」）
  → cluster 已成案 → attach_report_to_case（公開時間軸多一筆「第 N 筆民眾回報」）
```

未達門檻的地點在後台「未成案通報」可「人工成案」，同樣進入待審核；沒有定位的通報無法歸到地點，另列於同一分頁（`GET /v1/platforms/{id}/reports?unlocated=true`），承辦可在地圖上補位置（`POST /v1/reports/{id}/locate`），之後依同一套規則歸點與成案。民眾提供的位置不會被覆寫。

定位時，前台以概略座標和類別查詢 500 公尺內的相似災情，最多顯示 5 筆。選擇同一災點後，送出時會在平台鎖內重新核對距離、類別及狀態。沒有選擇時沿用原有的自動聚合規則。

後台顯示同一平台 2 公里內最多 6 件未結案件。先分相似類別與其他類別，再按 100 公尺距離區間與成案時間差排序。併案只接受未登錄 EMIC 案號的待審核來源。通報及照片歸入主案，重新計算回報人數，舊連結沿用主案進度。進度通知依主案和收件地址去重，取消訂閱也作用於同案同地址的全部通報。

## 5. 案件狀態機與審核點

```text
pending_review ──上報 EMIC（回填 EMIC 案號）──▶ reported_emic ──▶ emic_processing ──▶ closed
      │                                              └──────（直接結案）──────────▲
      ├──民間可處理──▶ community_open ──提交聯絡資料及處理前後照片──▶ community_submitted
      │                    ▲                                          │
      │                    └─────────── 退回補件 ─────────────────────┤
      │                                                    承辦確認通過 ──▶ closed
      ├──併入主案──▶ merged
      └──不成案──▶ dismissed（community_open 也可改判不成案）

退回審核（POST /v1/cases/{id}/reopen，必填原因）：
  reported_emic／emic_processing／community_open／community_submitted／closed／dismissed ──▶ pending_review
```

- `domain/case_states.py` 是唯一真相來源：`TRANSITIONS`、`PUBLIC_LABELS`、`PUBLIC_PHASE`（pending／active／community／done／dismissed／merged）、`TRACK_OF`、各軌道的 `PROGRESS_PATHS`。
- `case_service.review` 實作審核點；`report_to_emic` 在 `EMIC_SUBMIT_URL` 設定時以 JSON 上報（欄位對照 `domain/emic.py`）。未設定或上報失敗時為人工登錄模式：承辦先在 EMIC 建案，**回填 EMIC 案號後案件才改為 `reported_emic`**，沒有案號時回 409、案件留在待審核。`update_emic` 登錄 EMIC 案號（內部，可更正、不可清空）、處理狀態與處理單位（公開）；`community_submit`／`community_confirm` 處理民眾協助。
- 退回審核（`case_service.reopen_review`，`POST /v1/cases/{id}/reopen`，權限 `review_cases`）：審核過的案件，含已結案與不成案，都可退回 `pending_review` 重新選擇處理方式，原因必填且只記在內部備註。退回時清除軌道、審核人／時間、EMIC 上報時間與處理狀態、民眾回報時間、結案時間；保留 EMIC 案號、照片與時間軸；案件所屬地點恢復為 `promoted`，新通報會併入同一案件，已結案的案件重新出現在公開地圖。公開時間軸只顯示「案件退回重新審核」，進度條自退回起重新計算。民間可處理改列上報 EMIC 也走這條路（退回 → 審核選上報 EMIC → 回填案號）。`/transition` 不接受 `pending_review`、`reported_emic` 或 `community_submitted`，也無法將民眾協助案件直接結案。
- 結案（closed）與不成案（dismissed）的案件及其通報不出現在公開地圖；結案案件仍可由連結開啟（訂閱者信件）。

## 6. 身分驗證與權限

- `core/security.get_principal`：`Authorization: Bearer`（有效帳號）→ `AUTH_REQUIRED=false` 且為開發環境時的開發模式 → 否則 401。整合或排程程式一律以帳號登入，系統不提供萬用服務金鑰。
- `domain/permissions.py`：承辦審核人員（view_console、review_cases、view_pii）、業務主管（最高權限，持有全部權限，含建立／刪除平台、LINE 綁定、帳號與角色指派）、系統管理者（view_console、manage_platforms、manage_line、manage_users、view_audit）。
- `auth_service`：Argon2id、JWT（含 token_version）、連續失敗鎖定（不存在的帳號行為一致）、伺服器端閒置逾時、強制變更密碼、首次啟動以 `INITIAL_ADMIN_*` 建立管理者、不可停用最後一位管理者。
- 前端 `lib/auth.ts` 快取 `/v1/auth/me`；`ConsoleShell` 是登入守門（未登入導向 `/login`、必須改密碼導向 `/console/account`、閒置 30 分鐘登出），並依權限顯示導覽與按鈕。

## 7. 通知

| 事件 | 對象 | 管道 |
|---|---|---|
| 新地點的第一筆通報（或無座標通報） | 縣府 LINE 群組與個人接收者 | `notification_service.staff_new_report`（附後台連結 `?tab=reports&report=<id>`） |
| 案件進入待審核（含退回審核） | 縣府 LINE 群組與個人接收者 | `staff_review_needed` |
| 民眾回報已協助處理 | 縣府 LINE 群組與個人接收者 | `staff_community_submitted` |
| 案件狀態變更（含成案、退回審核） | 勾選接收進度的通報民眾 | `notify_reporters`（Email，附取消連結） |

- LINE 綁定（權限 `manage_line`）：管理者取得 6 碼代碼，把機器人邀進群組並輸入「綁定 代碼」；`/v1/line/webhook` 驗證簽章後綁定（`line_service`）。也可手動輸入群組 ID。個人接收者加機器人好友後在一對一聊天輸入同一組代碼即可訂閱（每平台上限 30 人，輸入「取消綁定」或封鎖機器人即退訂，管理者也可在後台移除）。
- 綁定代碼、群組 ID 與個人的 LINE 使用者 ID 存在 `platform.configuration` 的 `line_*` 鍵，只由 `line_service` 讀寫（綁定代碼 30 分鐘過期、群組綁定後立即更換）：`GET /v1/platforms/{id}` 不輸出這些鍵、`PATCH` 也不接受；後台以 `GET /v1/platforms/{id}/line` 取得狀態（個人只給不可逆的代號，綁定代碼僅 `manage_line` 可見）。
- 未設定憑證 → `simulated`；平台沒有任何群組或個人接收者 → `skipped`；實際送出在短暫背景執行緒進行，結果寫入 `notification_logs`。

## 8. 隱私分離

| | 內部 API（登入） | 公開 API `/v1/public` |
| --- | --- | --- |
| 座標 | 精確 | 四捨五入至 3 位小數（≈110 m） |
| 地址、描述 | 具 view_pii 權限者於案件／單筆通報看原文；地圖、清單與其他角色只有路段與遮蔽後文字 | `mask_address`：去門牌／巷弄／樓層 |
| 姓名／電話／Email | 僅 view_pii 角色於案件／單筆通報可見，並寫入 `pii.viewed`；清單一律不含 | 不輸出；自由文字經 `redact_text` |
| EMIC 案號 | 可見 | 不輸出（處理狀態與處理單位公開） |
| 案件事件 | 含內部備註 | 僅 `public=true` |
| 照片 | 全部（只含像素；未公開者以登入身分讀取） | `public=true`，且通報未排除、案件非不成案、平台已發布 |

## 9. 官方資料層

```text
Government API → connectors/<source>.fetch_*() → map_*()（純函式，離線測試）→ GeoFeature[]
  → official_data_service.get_layer(platform, layer)（TTL 快取、狀態 ok / disabled / unavailable / not_enabled）
  → /v1/public/platforms/{slug}/layers/{layer} → TerrainMap
```

憑證不存在 → `ConnectorDisabled` → 圖層 `disabled`；上游錯誤 → `ConnectorError` → `unavailable`。兩者都不會產生假資料。所有對外連線經 `connectors/base.py`：僅 https、預設憑證與主機名驗證、轉址與回應大小受限。公開端圖層只回固定文字的原因，且不等待上游超過 3 秒。

第二波來源：`ardswc.py`（警戒 JSON＋年度 SHP，TWD97→WGS84）、`tdx.py`（CCTV、路況消息）、`moi_population.py`、`taipower.py`、`cwa.py` 雷達回波（後端裁切縮圖、WebP 快取回放）、`wra.py` 水庫。水庫與停電位置為鄉鎮示意（`indicative`）。

## 10. 前端

- `app/p/[slug]`：地圖首頁（狀態列：目前災情／審核中／處理中／民眾可協助；可選資料圖層；右側或底部案件面板；地圖上醒目的「我要通報災情」）、處理進度清單、案件頁（進度條依軌道、EMIC 狀態、「我來協助處理」表單）、通報表單（大字、GPS、照片、已設定寄信方式時可選填 Email 訂閱、個資告知）。
- `app/embed/[slug]`：無站框的嵌入地圖；`next.config.js` 只允許 `EMBED_ALLOWED_ORIGINS` 以 iframe 嵌入 `/embed/*`，其他頁面 `frame-ancestors 'self'`。
- `app/console`：災害平台清單、平台後台（嚴重程度分級卡、LINE 綁定狀態橫幅、地圖＋全部未結案／待審核／EMIC／民眾協助／已結案佇列、未成案通報（含沒有定位的通報）、通知紀錄、成案規則、官方情資）、案件工作台、建立平台、帳號管理、稽核紀錄、變更密碼。
- 字級：Tailwind 文字級距整體放大一級，固定像素字級＋2px，按鈕與輸入框加高。
- `components/TerrainMap`：MapLibre GL，OpenFreeMap 向量底圖（中文標籤）＋ AWS Terrain Tiles 3D 地形；案件標竿（顏色＝類別、外圈＝處理階段、數字＝回報人數）、未成案聚類、去識別化通報、熱區、官方圖層、雷達回放。

### 3D 地圖效能守則

開啟地形後 MapLibre 會把非符號圖層烘焙進每塊地磚的貼圖，任何每幀變動的資料或樣式都會讓地磚整疊重畫。`TerrainMap` 因此：資料更新拆成案件／官方圖層兩條獨立路徑；畫布像素比上限 1.25；俯角 46°；地形與山影共用同一個 DEM source；拖動或縮放期間暫停雷達回放；DOM 標竿停用對地形深度緩衝的逐幀讀回（`readPixels`）。

地形高程造成的鏡頭偏移：`flyTo({center})` 的 center 是水平座標，開啟 3D 地形後高海拔案件會投影到畫面中心上方；`TerrainMap` 在 `moveend` 後以 `map.project()` 量測實際落點並 `panBy` 修正。

### 傳輸成本

所有輪詢在 `document.hidden` 時暫停；地圖資料以內容簽章（`featureSignature`）比對，內容相同就不重新上傳 GPU 緩衝；官方情資只在分頁開啟時抓取；雷達影像裁切縮圖並以 `max-age=86400, immutable` 快取。

## 11. 示範資料

`demo_seed_service` 以真實 pipeline 重播南投豪雨情境（通報 → 聚合 → 成案 → 審核 → EMIC 登錄／民眾協助 → 結案），時間戳回推；`seed_into_platform` 可把同一故事帶入任何平台，非南投縣以鄉鎮為單位平移座標並改寫地址（見 `_site_transform`：鄉鎮參考點、依縣市幾何決定位移上限、同鄉鎮共用縮放係數，不會落海、不會捏造不存在的鄉鎮）。

`DEMO_MODE` 開啟時，建立新平台會把生成的平台整理到最新 `DEMO_KEEP_GENERATED` 個（0 或負數全部保留）。內建南投示範平台、有任何非示範通報或已綁定 LINE 的平台、同一請求剛建立的平台不會被刪除；服務啟動時不做整理。

### 鄉鎮參考點（全國 368 個）

`app/utils/town_centroids.py` 是**產生出來的**，不要手改。來源是內政部消防署「避難收容處所點位檔」(data.gov.tw 73242)：每個鄉鎮市區取該轄內所有收容處所座標的中位數。重新產生：

```bash
cd apps/api
python scripts/derive_town_centroids.py    # → scripts/out/town_centroids.json
python scripts/render_town_centroids.py    # → app/utils/town_centroids.py（路徑固定，不接受參數）
```

### 縣市界與縣外定位

`app/data/county_boundaries.json` 也是產生出來的，來源是內政部國土測繪中心「直轄市、縣市界線」（data.gov.tw 7442，版本記在檔案的 `source`），已簡化到約 100 公尺。下載 SHP 壓縮檔後重新產生：

```bash
cd apps/api
python scripts/derive_county_boundaries.py <壓縮檔> <版本，例如 1140318>
```

- 超出縣界 500 公尺以上才算縣外，避免定位誤差誤判縣界邊的民眾。後端 `geo.outside_county` 與前端 `lib/countyArea.ts` 規則相同。
- 手機定位在縣外時，通報頁先不放圖釘，提醒民眾改點災情發生處；民眾確認後仍可使用該位置，通報不會被擋下。比對在手機上進行。
- 後端收到縣外座標時照常收件，但不推定鄉鎮（案件地點為「位置待確認」）；民眾自己選的鄉鎮會保留。
