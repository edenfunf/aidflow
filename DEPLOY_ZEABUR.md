# Zeabur 部署手冊

安裝在自有伺服器與網域請看 [docs/INSTALL.md](./docs/INSTALL.md)。

本手冊說明如何把 AidFlow 部署到 Zeabur：同一個專案裡三個服務，**PostgreSQL ＋ FastAPI 後端 ＋ Next.js 前端**。
兩個 Dockerfile（`apps/api/Dockerfile`、`apps/web/Dockerfile`）就是部署設定，不需要額外的 YAML。

```
使用者 ──► aidflow-web（Next.js） https://aidflow.tw
               │  同網域推導出 api.<host>，或用 NEXT_PUBLIC_API_BASE_URL 覆寫
               ▼
           aidflow-api（FastAPI，開機自動跑 alembic upgrade head） https://api.aidflow.tw
               │  DATABASE_URL = ${POSTGRES_CONNECTION_STRING}
               ▼
           PostgreSQL（Zeabur 服務）
```

## 服務組成

| 服務 | 來源 | 網域 |
| --- | --- | --- |
| PostgreSQL | Zeabur 提供的 PostgreSQL 16 | 不對外 |
| `aidflow-api` | `apps/api`（Dockerfile） | `api.<主網域>`，例如 `api.aidflow.tw` |
| `aidflow-web` | `apps/web`（Dockerfile） | `<主網域>` 與 `www.<主網域>`（302 導向主網域），例如 `aidflow.tw` |

網址：

- 民眾通報網站 <https://aidflow.tw/p/{slug}>
- 嵌入地圖 <https://aidflow.tw/embed/{slug}>
- 政府管理後台（需登入） <https://aidflow.tw/console>
- 戰情牆 <https://aidflow.tw/p/{slug}/wall>
- API 健康檢查 <https://api.aidflow.tw/v1/health>

## 部署與更新

可在 Zeabur 主控台連接 GitHub repo 部署，也可用 CLI 從本機上傳：

```bash
npx zeabur@latest auth login          # 或 export ZEABUR_TOKEN=...
cd apps/api && npx zeabur@latest deploy --service aidflow-api
cd ../web && npx zeabur@latest deploy --service aidflow-web
```

CLI 會問 project / environment，選本專案與 `production`。
後端每次啟動都會自己跑 `alembic upgrade head`，不用手動 migrate。

注意事項：

- **前端不能直接在 `apps/web` 內上傳**：CLI 會把 `node_modules`／`.next` 一起打包，可能超過平台的
  上傳大小上限。請從只含版控檔案的乾淨副本部署：

  ```bash
  mkdir /tmp/webdeploy && cd apps/web && git ls-files -z . | tar --null -T - -cf - | tar -xf - -C /tmp/webdeploy
  cd /tmp/webdeploy && npx zeabur@latest deploy --service-id <WEB_SERVICE_ID>
  ```

- **照片需要 Volume**：`MEDIA_ROOT=/app/media` 在容器內，未掛載 Volume 時每次重新部署或重啟，
  上傳的照片檔都會消失（資料庫紀錄還在，圖片變 404）。正式收案前請在 Zeabur 主控台為 `aidflow-api`
  掛一個 Volume 到 `/app/media`（容器以非 root 的 `appuser` 執行，掛載後要確認該目錄可寫）。
- **重啟後記憶體快取是空的**：官方圖層第一次載入要等上游（數秒），雷達回放從 1 幀重新累積。
  部署後請把各圖層開過一次預熱。
- 服務啟動或重新部署不會刪除任何平台。`DEMO_MODE=true` 時，只在建立新平台時把較舊的「生成的平台」清到剩 `DEMO_KEEP_GENERATED` 個；
  內建南投示範平台、有任何非示範通報或已綁定 LINE 的平台不會被清除。
- 前後端請從同一次提交部署；不能同時時**先部署前端**（新版 API 要求照片上傳附 `X-Upload-Token`，舊版前端的照片會上傳失敗，通報本身仍會成立）。
- 前端的啟動指令必須是 Dockerfile 的 `node --require ./security-headers.cjs server.js`；若在 Zeabur 自訂啟動指令，請保留 `--require`，
  否則 Next.js 自身的轉址不帶安全標頭。

## LINE 群組通知設定

1. LINE Developers 建立 Messaging API channel（即一個 LINE 官方帳號）。在 LINE Official Account Manager
   開啟「允許加入群組或多人聊天室」，並關閉自動回應訊息。
2. 在 `aidflow-api` 的 Variables 設定 `LINE_CHANNEL_ACCESS_TOKEN`（長期 Channel access token）與
   `LINE_CHANNEL_SECRET`，重啟服務。
3. LINE Developers → Messaging API → Webhook URL 填 `https://api.aidflow.tw/v1/line/webhook`，
   開啟 Use webhook，按 Verify 應顯示成功。
4. 系統管理者登入後台 → 平台頁 →「LINE 通知」分頁：頁面會顯示機器人名稱與加好友連結、金鑰是否有效、
   本月推播額度。把機器人邀進承辦群組，在群組輸入頁面上的「綁定 XXXXXX」，再按「發送測試訊息」確認。
   代碼 30 分鐘內有效（頁面顯示到期時間，逾時自動換新），群組綁定成功後立即失效。

   只想發給個人：該員加機器人為好友，在與機器人的一對一聊天輸入同一行「綁定 XXXXXX」即可
   （代碼有效期間內可多人使用，與群組並存；個人輸入「取消綁定」或封鎖機器人即停止，管理者也可在頁面上移除）。

   已綁定群組的平台不能用代碼改綁：請先按「解除群組綁定」，或由管理者以群組 ID 手動綁定。
   同一個 LINE 帳號或群組一小時內輸入 5 次錯誤代碼後，該小時內不再受理。
   逾 10 分鐘的 webhook 事件不處理；API 紀錄若對剛送出的訊息出現
   「LINE webhook event ignored: its timestamp is …」，表示伺服器時間不正確。

推播額度：免費方案每月則數有限，而且**推到群組是以群組人數計算則數**（10 人群組收到 1 則通知 = 10 則；發給個人每人算 1 則）。
額度用完後推播會失敗（通知紀錄會顯示原因），請依群組人數與預期通報量選擇方案。

## 環境變數

後端（`aidflow-api`）：

下表是**應有的設定**，不代表線上服務當下的值；實際值以 Zeabur 主控台的 Variables 為準。

| 變數 | 應設定的值 | 說明 |
| --- | --- | --- |
| `PUBLIC_DEPLOYMENT` | `true` | 檢查 HTTPS 來源、密鑰、帳號、限流與示範模式，不合格時停止啟動 |
| `ENVIRONMENT` | `production` | 正式模式：缺少密鑰、`AUTH_REQUIRED=false` 或 `CORS_ORIGINS=*` 時拒絕啟動，並關閉 `/docs`、`/openapi.json` |
| `DATABASE_URL` | `${POSTGRES_CONNECTION_STRING}` | Zeabur 服務間變數，會自動展開 |
| `AUTH_REQUIRED` | `true` | 後台端點需登入 |
| `AUTH_SECRET` | （祕密，32 字元以上隨機字串） | 登入權杖簽章；未設定時服務拒絕啟動 |
| `DATA_ENCRYPTION_KEY` | （祕密，`openssl rand -hex 32`） | 通報者稱呼／電話／Email 加密保存；請備份，不可更換 |
| `INITIAL_ADMIN_PASSWORD` | （祕密，高強度） | 資料庫沒有帳號時建立第一位系統管理者（帳號名稱為 `INITIAL_ADMIN_USERNAME`，建議改掉預設值）。須符合密碼規則（至少 10 字元、兩種字元類型），首次登入一律須先變更；**帳號建立後請移除此變數**（未移除時每次啟動都會提醒） |
| `API_PUBLIC_BASE_URL` | `https://api.aidflow.tw` | 照片等公開檔案的完整網址 |
| `LINE_CHANNEL_ACCESS_TOKEN` / `LINE_CHANNEL_SECRET` | （祕密） | 縣府 LINE 群組通知；webhook 設為 `https://api.aidflow.tw/v1/line/webhook` |
| `SMTP_HOST` 等 `SMTP_*` | （選用） | 民眾進度通知信；未設定時記錄為模擬。一律 TLS（465 隱含 TLS，其餘埠 STARTTLS），`SMTP_STARTTLS` 已停用 |
| `EMIC_SUBMIT_URL` / `EMIC_API_TOKEN` | 未設定 | EMIC 規格提供前維持人工登錄 |
| `DEMO_MODE` | `false`（收真實通報時） | `true` 才開放示範資料帶入，建立新平台時自動整理較舊的「生成的平台」（不動有真實通報或已綁定 LINE 的平台）；只供展示，正式收案前必須為 `false` |
| `RATE_LIMIT_REPORTS_PER_MINUTE` / `_LAYERS_` / `_LOGIN_` / `_UPLOADS_` | 不設定（預設 `10` / `60` / `10` / `30`） | 每 IP 每分鐘上限。同一辦公室共用一個對外 IP 而不敷使用時，只調高通報與圖層兩項；登入維持預設 `10`（調高等於放寬密碼猜測的速度） |
| `OFFICIAL_DATA_STALE_SECONDS` | `900`（預設） | 官方圖層快取過期後，這段時間內先回舊資料並在背景更新 |
| `SLOW_REQUEST_LOG_MS` | `1000`（預設） | 超過此毫秒數的請求在 log 留下 `SLOW …ms METHOD path` |
| `DEMO_KEEP_GENERATED` | `1`（預設） | 生成的平台保留最新 N 個；`0` 或負數全部保留。只在 `DEMO_MODE=true` 時有作用 |
| `AUTH_IDLE_MINUTES` | `30`（預設） | 伺服器端閒置逾時；`0` 關閉 |
| `AUTH_FORCE_PASSWORD_CHANGE` | `true`（公開服務必填） | `true` 時管理者建立或重設的密碼須於下次登入變更，由伺服器端強制 |
| `RATE_LIMIT_PUBLIC_GET_PER_MINUTE` / `RATE_LIMIT_MEDIA_PER_MINUTE` | `3000` / `6000`（預設） | 公開查詢、公開照片與雷達圖檔的每 IP 上限；`0` 不限制 |
| `RATE_LIMIT_REPORTS_PLATFORM_PER_MINUTE` | `0`（預設，不限制） | 單一平台每分鐘通報總量；開啟後灌水攻擊會讓真正的民眾也收到 429 |
| `MAX_BODY_BYTES` / `MAX_PUBLIC_BODY_BYTES` | `1048576` / `65536`（預設） | JSON 本文上限；照片路徑另依單檔 8 MB 計算 |
| `PUBLIC_CACHE_SECONDS` / `OFFICIAL_DATA_PUBLIC_WAIT_SECONDS` | `10` / `3`（預設） | 公開現況與地圖的快取秒數；公開圖層等待政府 API 的上限 |
| `LINE_BIND_CODE_MINUTES` / `LINE_BIND_MAX_FAILED_ATTEMPTS` / `LINE_WEBHOOK_MAX_AGE_MINUTES` | `30` / `5` / `10`（預設） | 綁定代碼效期、每小時錯誤次數、webhook 事件時效 |
| `LINE_NEW_REPORT_PUSH_LIMIT` / `LINE_NEW_REPORT_PUSH_WINDOW_SECONDS` | `20` / `600`（預設） | 「新災情通報」逐筆推播節流，超過改為摘要 |
| `EMAIL_MAX_PER_ADDRESS_PER_HOUR` / `_PER_DAY` | `10` / `30`（預設） | 同一收件位址的進度信上限 |
| `OUTBOUND_REDIRECT_HOSTS` / `CWA_RADAR_IMAGE_HOSTS` | 未設定 / `cwaopendata.s3.ap-northeast-1.amazonaws.com`（預設） | 資料來源改由其他主機提供檔案時，把主機名稱列在這裡 |
| `CORS_ORIGINS` | `https://aidflow.tw` | 允許呼叫 API 的前端網域，逗號分隔；不可用 `*` |
| `TRUST_FORWARDED_FOR` | `true` | Zeabur 在反向代理後方，頻率限制才看得到真實來源位址 |
| `WEB_PUBLIC_BASE_URL` | `https://aidflow.tw` | 產生對外連結用 |
| `MEDIA_ROOT` | `/app/media` | 上傳檔案位置 |
| `REPORTER_HASH_SALT` | （祕密） | 通報者去識別化雜湊鹽；未設定時服務拒絕啟動 |
| `CWA_API_KEY` | （祕密） | 中央氣象署：雷達、雨量、警特報 |
| `TDX_CLIENT_ID` / `TDX_CLIENT_SECRET` | （祕密） | TDX：CCTV、路況 |
| `NCDR_CAP_FEED_URL` | 未設定 | 未設定時 `official_alert` 圖層會標註來源缺漏 |

沒有金鑰的官方資料（水利署、水保署、內政部、台電、南投 CKAN）不需設定就會運作。

前端（`aidflow-web`）：`EMBED_ALLOWED_ORIGINS`（建置時讀取）列出可用 iframe 嵌入 `/embed/{slug}` 的縣府網站，例如 `https://www.nantou.gov.tw`（每項必須是 `https://主機[:埠]` 或 `https://*.主機`，其他寫法在建置時忽略並警告）。
`API_INTERNAL_BASE_URL`（執行時讀取，建議設為 `https://api.aidflow.tw`）讓不存在的平台或案件網址回真正的 404；未設定時這類網址回 200 的「找不到」頁面。
`SECURITY_CONTACT`（執行時讀取，`mailto:` 或 `https://`）為營運單位的資安聯絡方式，公布於 `/.well-known/security.txt`；未設定時該網址回 404。
CSP 的 API 來源由請求的 Host 推導為 `api.<host>`；若部署後檢查第一項顯示的不是 `https://api.aidflow.tw`，請把 `NEXT_PUBLIC_API_BASE_URL` 設為該網址並重新建置。
`apps/web/lib/api.ts` 在 `NEXT_PUBLIC_API_BASE_URL`
為空時，會從目前網域推導出 `api.<host>`；`apps/web/Dockerfile` 的
`ARG NEXT_PUBLIC_API_BASE_URL=""` 就是刻意留空讓這個推導生效。
若前後端不是同一個母網域，才需要在 build 時傳入完整 API 網址。

## 綁定網域

Zeabur 主控台 → 服務 → **Domains** → Add Domain。網域的 DNS 若由 Zeabur 代管，加完即生效，憑證自動簽發；
DNS 在其他業者時，依主控台顯示的紀錄自行新增 CNAME。

## 部署後檢查

```bash
curl -sI https://aidflow.tw/ | grep -i content-security-policy   # img-src 與 connect-src 須含 https://api.aidflow.tw，否則瀏覽器會擋下所有 API 呼叫
curl -s https://api.aidflow.tw/v1/health                          # {"status":"ok","service":"aidflow-api"}（未登入只回這兩項）
curl -s -o /dev/null -w '%{http_code}\n' https://api.aidflow.tw/v1/platforms   # 401：後台端點需登入
curl -sI https://api.aidflow.tw/v1/health/                        # 404、帶 strict-transport-security、沒有 server: uvicorn
curl -s -D- -o /dev/null -H 'Origin: https://evil.example' https://api.aidflow.tw/v1/health   # 沒有 access-control-allow-*
curl -s https://api.aidflow.tw/v1/public/platforms
```

需要時手動帶入示範資料：於後台平台頁按「帶入示範資料」，或以腳本建立內建示範平台（密碼不經命令列，不會出現在行程清單與 shell 紀錄）：

```bash
read -r ADMIN_USERNAME; read -rs ADMIN_PASSWORD; export ADMIN_USERNAME ADMIN_PASSWORD
API_BASE_URL=https://api.aidflow.tw WEB_BASE_URL=https://aidflow.tw bash client/seed_demo.sh
unset ADMIN_PASSWORD
```

部署後再以瀏覽器確認（本機沒有正式金鑰、無法預先驗證的項目）：

- 公開表單送出一筆附兩張照片的通報，兩張都要上傳成功；後台開啟不成案案件，照片仍看得到（標示「未公開」）。
- 開啟一筆既有、留有聯絡資料的通報，電話與稱呼可正常顯示（加密套件升級後的讀取）。
- 瀏覽器主控台沒有「Content Security Policy」訊息；CCTV 縮圖、雷達、雨量圖層、LINE 機器人頭像正常。
- 「LINE 通知」按一次「發送測試訊息」；有設定 SMTP 時寄一封真實的進度通知信。
- 稽核紀錄中，從兩個不同網路登入的紀錄應顯示不同 IP。若相同，把 `RATE_LIMIT_PUBLIC_GET_PER_MINUTE` 與
  `RATE_LIMIT_MEDIA_PER_MINUTE` 設為 `0`，並先修正來源位址的判定。
- 服務啟動紀錄中的「部署設定提醒」逐項檢視。`DATA_ENCRYPTION_KEY` 不可直接更換。

## 祕密管理

金鑰只放在 Zeabur 的 Variables 與本機 `.env`（已被 `.gitignore` 忽略），
不會進入 repo。輪替 Zeabur API token：Zeabur → Settings → Developer → API Tokens。
