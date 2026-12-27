# 安裝手冊（自有伺服器）

本手冊說明如何把 AidFlow 安裝在機關自有的 Linux 伺服器與網域上，以 Docker Compose 執行，不依賴特定雲端業者。
文中網域 `aidflow.example.gov.tw` 為範例，請一律換成自己的網域。

```text
瀏覽器 ──443──► 反向代理（TLS）─┬─► web（Next.js，:3000）   https://aidflow.example.gov.tw
                                 └─► api（FastAPI，:8000）   https://api.aidflow.example.gov.tw
                                          └─► db（PostgreSQL 16，不對外）
```

## 1. 需求

| 項目 | 需求 |
| --- | --- |
| 作業系統 | 64 位元 Linux（x86_64 或 arm64），能執行 Docker Engine |
| Docker | Docker Engine 與 Docker Compose **2.24.4 以上**（`docker compose version` 確認）、`git`、`openssl` |
| CPU／記憶體 | 2 核心、4 GB 以上。平時四個容器合計約 0.5 GB；照片解碼時 API 可能短暫用到約 0.4 GB 以上，請為 API 保留 1 GB；前端建置時約需 1.5–2 GB |
| 磁碟 | 40 GB 以上。映像檔與建置快取約 3–5 GB，其餘供資料庫、照片（單張上限 8 MB）、紀錄與備份使用 |
| 網域 | 兩個主機名稱（建議），或一個，見「3. 網址配置」。DNS 指向伺服器或機關的入口設備 |
| 對內連接埠 | 只對外開放 443 與 80（80 用於轉址與自動憑證）。3000、8000 只綁在 `127.0.0.1`；資料庫不發布連接埠 |
| 時間 | 主機需與 NTP 同步（登入權杖、LINE webhook 以時間判斷效期） |

對外連線（只需 HTTPS 443，有出口防火牆時請放行）：

- 安裝與更新：原始碼 repo、`pypi.org`／`files.pythonhosted.org`、`registry.npmjs.org`、`deb.debian.org`、`dl-cdn.alpinelinux.org`
  （Debian 與 Alpine 套件庫可能走 80），以及 Docker Hub：`registry-1.docker.io`、`auth.docker.io`、`production.cloudfront.docker.com`
  （目前映像檔內容的實際下載主機）、`production.cloudflare.docker.com` 與 `docker-images-prod.6aa30f8b08e16409b46e0173d6de2f56.r2.cloudflarestorage.com`
  （Docker 使用過的其他下載主機）。Docker 可能更換下載主機，以其官方清單（<https://docs.docker.com/desktop/setup/allow-list/>）為準；
  `docker pull` 卡住或逾時時，先看防火牆紀錄中被擋的主機名稱。無法放行時，改用機關內部的映像檔快取
  （Docker daemon 的 `registry-mirrors`），或在可連外的主機建置後以 `docker save`／`docker load` 搬入。
- 官方資料：`opendata.cwa.gov.tw`、`cwaopendata.s3.ap-northeast-1.amazonaws.com`、`opendata.wra.gov.tw`、`data.nantou.gov.tw`、
  `opdadm.moi.gov.tw`、`ls.ardswc.gov.tw`、`alerts.ncdr.nat.gov.tw`、`data.moa.gov.tw`、`tdx.transportdata.tw`、`www.ris.gov.tw`、`service.taipower.com.tw`。
- 選用：`api.line.me`（LINE）、郵件伺服器、EMIC 端點、自動憑證的 ACME 服務（Let's Encrypt 等）。
- **使用者的瀏覽器**會直接連到地圖服務，清單見 [SECURITY_AND_LIMITATIONS.md](../SECURITY_AND_LIMITATIONS.md) 的「第三方連線」。

## 2. 取得程式碼

`<REPO_URL>` 為本 repo 頁面「Code」按鈕顯示的網址。

```bash
sudo mkdir -p /opt/aidflow && sudo chown "$USER" /opt/aidflow
umask 022        # 映像檔沿用檔案權限，容器內的非 root 帳號要讀得到程式；預設 umask 較嚴的主機一定要設
git clone <REPO_URL> /opt/aidflow
cd /opt/aidflow
```

以下指令都在 `/opt/aidflow` 執行，使用者需能執行 `docker`（加入 `docker` 群組等同取得 root 權限，請限於維運人員）。

## 3. 網址配置（前端如何找到 API）

API 網址在**建置前端映像時**決定：

| 方式 | 設定 | 說明 |
| --- | --- | --- |
| A. 兩個主機名稱（預設） | `NEXT_PUBLIC_API_BASE_URL` 留空 | 網站在 `https://<主機>` 時，瀏覽器自動使用 `https://api.<主機>`（主機開頭的 `www.` 會先去掉）。需要 `api.<主機>` 的 DNS 與憑證 |
| B. 一個主機名稱 | `NEXT_PUBLIC_API_BASE_URL=https://aidflow.example.gov.tw` | 反向代理把 `/v1/*` 轉給 API，其餘給網站。只需一筆 DNS 與一張憑證 |
| C. 其他 API 主機名稱 | `NEXT_PUBLIC_API_BASE_URL=https://aidflow-api.example.gov.tw` | 例如只有 `*.example.gov.tw` 萬用憑證時（萬用憑證**不含** `api.aidflow.example.gov.tw` 這種多一層的名稱） |

值只能是 `https://主機[:埠]`，不含路徑。同一個值也會寫入 CSP，變更後須重新建置前端：`docker compose up -d --build web`。
三種方式的 `API_PUBLIC_BASE_URL` 都填瀏覽器實際使用的 API 網址。

系統回應帶有 HSTS（`includeSubDomains`）：使用者造訪後，該主機**及其子網域**兩年內只能以 HTTPS 連線。請使用專用的子網域，不要直接裝在機關的主網域上。

## 4. 產生設定檔與密鑰

先填入下列三個變數，再產生 `.env`（含全部必要密鑰）：

```bash
cd /opt/aidflow
WEB_DOMAIN=aidflow.example.gov.tw
API_DOMAIN=api.$WEB_DOMAIN
SECURITY_CONTACT=        # 貴機關的資安聯絡方式，例：mailto:security@<貴機關網域>；會公開，未決定前留空
mkdir -p deploy/certs deploy/local && chmod 700 deploy/certs
touch .env && chmod 600 .env
cat > .env <<EOF
COMPOSE_FILE=docker-compose.yml:docker-compose.prod.yml
COMPOSE_PROJECT_NAME=aidflow
COMPOSE_PROFILES=proxy
WEB_DOMAIN=$WEB_DOMAIN
API_DOMAIN=$API_DOMAIN
WEB_PUBLIC_BASE_URL=https://$WEB_DOMAIN
API_PUBLIC_BASE_URL=https://$API_DOMAIN
CORS_ORIGINS=https://$WEB_DOMAIN
NEXT_PUBLIC_API_BASE_URL=
POSTGRES_PASSWORD=$(openssl rand -hex 24)
AUTH_SECRET=$(openssl rand -hex 32)
DATA_ENCRYPTION_KEY=$(openssl rand -hex 32)
REPORTER_HASH_SALT=$(openssl rand -hex 32)
INITIAL_ADMIN_USERNAME=aidflow-admin
INITIAL_ADMIN_PASSWORD=$(openssl rand -hex 12)
AUTH_REQUIRED=true
TRUST_FORWARDED_FOR=true
DEMO_MODE=false
SECURITY_CONTACT=$SECURITY_CONTACT
EMBED_ALLOWED_ORIGINS=
EOF
```

此指令會覆寫既有的 `.env`，只在第一次安裝時執行。之後以編輯器修改，修改後執行 `docker compose up -d`（標示「建置」的變數要加 `--build`）。
`.env` 不會進版控；權限維持 `600`。自行填寫的值若含 `$`、`#`、空白或引號，請以單引號包住；`POSTGRES_PASSWORD` 只用英數字（會組成連線網址）。

方式 B（單一主機名稱）另需修改：

```bash
sed -i -e 's#^API_DOMAIN=.*#API_DOMAIN=#' \
       -e "s#^API_PUBLIC_BASE_URL=.*#API_PUBLIC_BASE_URL=https://$WEB_DOMAIN#" \
       -e "s#^NEXT_PUBLIC_API_BASE_URL=.*#NEXT_PUBLIC_API_BASE_URL=https://$WEB_DOMAIN#" .env
echo 'CADDYFILE=./deploy/Caddyfile.single-domain' >> .env
```

方式 C（其他 API 主機名稱）另需修改（先換成實際的 API 主機名稱）：

```bash
API_DOMAIN=aidflow-api.example.gov.tw
sed -i -e "s#^API_DOMAIN=.*#API_DOMAIN=$API_DOMAIN#" \
       -e "s#^API_PUBLIC_BASE_URL=.*#API_PUBLIC_BASE_URL=https://$API_DOMAIN#" \
       -e "s#^NEXT_PUBLIC_API_BASE_URL=.*#NEXT_PUBLIC_API_BASE_URL=https://$API_DOMAIN#" .env
```

完成後以 `grep -E '_DOMAIN|_BASE_URL|CORS|^CADDYFILE|^SECURITY_CONTACT' .env` 確認。

### 必要設定

| 變數 | 說明 |
| --- | --- |
| `COMPOSE_FILE` | 加上 `docker-compose.prod.yml`：固定 `ENVIRONMENT=production`、`PUBLIC_DEPLOYMENT=true`（缺少密鑰、`AUTH_REQUIRED=false`、`CORS_ORIGINS` 含 `*` 時 API 拒絕啟動；關閉 `/docs`）、容器自動重新啟動、紀錄輪替、不發布資料庫連接埠 |
| `POSTGRES_PASSWORD` | 資料庫密碼。只在第一次建立資料庫時生效，之後改 `.env` 不會改到資料庫 |
| `AUTH_SECRET` | 登入權杖簽章，至少 32 字元。更換後所有人須重新登入 |
| `DATA_ENCRYPTION_KEY` | 通報者稱呼／電話／Email 的加密金鑰。**不可更換、不可遺失**，否則既有聯絡資料永遠無法解密 |
| `REPORTER_HASH_SALT` | 通報者去識別化雜湊鹽。不要更換 |
| `WEB_PUBLIC_BASE_URL`、`API_PUBLIC_BASE_URL` | 通知信、LINE 訊息與照片連結使用的網址 |
| `CORS_ORIGINS` | 允許呼叫 API 的網站，逗號分隔，不可用 `*` |
| `TRUST_FORWARDED_FOR` | 反向代理後方必須為 `true`，頻率限制與稽核才看得到真實來源位址（見「5. 反向代理」） |
| `INITIAL_ADMIN_USERNAME`、`INITIAL_ADMIN_PASSWORD` | 資料庫沒有任何帳號時建立第一位系統管理者；密碼至少 10 字元、含兩種字元類型。建立後清空密碼 |
| `SECURITY_CONTACT` | 貴機關的資安聯絡方式，公布於 `/.well-known/security.txt`。必須是 `mailto:` 或 `https://`，可用逗號列多個；未設定或格式不符時該網址回 404 |
| `DEMO_MODE` | 必須為 `false`。`true` 會開放示範資料產生器 |

### 選用設定

完整清單與預設值見 [.env.example](../.env.example)；未寫入 `.env` 的變數使用預設值。

| 變數 | 沒有設定時 |
| --- | --- |
| `LINE_CHANNEL_ACCESS_TOKEN`、`LINE_CHANNEL_SECRET` | LINE 通知不會送出：尚未綁定群組或個人時記錄為「略過」，已綁定但沒有金鑰時記錄為「模擬」；webhook 一律拒收。其餘功能正常 |
| `RESEND_API_KEY` 或 `SMTP_HOST`、`SMTP_PORT`、`SMTP_USERNAME`、`SMTP_PASSWORD`；以及 `SMTP_FROM` | 兩種寄信方式都沒有設定時，通報表單不提供 Email 欄位與進度訂閱，已訂閱者的進度信只記錄為「模擬」，不寄出。`RESEND_API_KEY` 以 HTTPS 經 [Resend](https://resend.com/) 寄信（寄件網域須先在 Resend 驗證），適用於封鎖對外 SMTP 的主機；兩者都設定時使用 Resend。SMTP 一律 TLS（465 隱含 TLS，其餘埠 STARTTLS） |
| `CWA_API_KEY` | 雨量、天氣特報、雷達圖層顯示「尚未設定金鑰」（[氣象資料開放平台](https://opendata.cwa.gov.tw/)免費申請） |
| `TDX_CLIENT_ID`、`TDX_CLIENT_SECRET` | 路況 CCTV、路況消息圖層不可用（[TDX](https://tdx.transportdata.tw/) 會員申請） |
| `NCDR_CAP_FEED_URL` | 官方警戒圖層標註缺少此來源 |
| `EMIC_SUBMIT_URL`、`EMIC_API_TOKEN` | 人工登錄模式：承辦於 EMIC 建案後回填案號。端點必須是 https |
| `EMBED_ALLOWED_ORIGINS`（建置） | 不允許其他網站嵌入 `/embed/{slug}`。例：`https://www.example.gov.tw https://*.example.gov.tw` |
| `RATE_LIMIT_REPORTS_PER_MINUTE`／`_UPLOADS_`／`_LAYERS_` | `10`／`30`／`60`（每 IP 每分鐘）。同一辦公室共用一個對外 IP 而不敷使用時可調高 |
| `RATE_LIMIT_LOGIN_PER_MINUTE` | `10`，不建議調高 |
| `RATE_LIMIT_PUBLIC_GET_PER_MINUTE`、`RATE_LIMIT_MEDIA_PER_MINUTE` | `3000`、`6000`；`0` 不限制 |
| `AUTH_FORCE_PASSWORD_CHANGE` | `true`（`docker-compose.prod.yml` 的固定值）：管理者建立或重設的帳號須於下次登入變更密碼 |
| `AUTH_TOKEN_HOURS`、`AUTH_IDLE_MINUTES`、`AUTH_MAX_FAILED_ATTEMPTS`、`AUTH_LOCK_MINUTES` | `12`、`30`、`5`、`15` |
| `API_HOST_PORT`、`WEB_HOST_PORT` | `8000`、`3000`（只綁 `127.0.0.1`）；主機上已被占用時更改 |
| `HTTP_PORT`、`HTTPS_PORT` | `80`、`443`（內附 Caddy 對外的連接埠）。方式 A（`api.<網域>`）須使用 443；改用其他連接埠時，`NEXT_PUBLIC_API_BASE_URL`、`WEB_PUBLIC_BASE_URL`、`API_PUBLIC_BASE_URL`、`CORS_ORIGINS` 都要寫出連接埠 |
| `TLS_CERT_DIR` | `./deploy/certs`（使用自備憑證時，憑證檔所在目錄） |

水利署、內政部、水保署、台電、南投縣資料開放平台不需金鑰。

## 5. 反向代理與 TLS

`TRUST_FORWARDED_FOR=true` 時，API 以 `X-Forwarded-For` 的**最後一個位址**為來源。因此直接面對 API 的代理必須以訪客位址**覆寫**這個標頭，
而且 API 不可繞過代理直接從外部連到。內附的範例都符合，並把請求本文上限設為 32 MB
（民眾處理回報最多三張 8 MB 照片；單項的精確上限由 API 執行）。安全標頭由程式輸出，代理不要重複加入。
前端的 CSP 由請求的 `Host` 推導，代理必須原樣轉送 `Host`。

### 方式一：內附的 Caddy 容器（`COMPOSE_PROFILES=proxy`）

設定檔為 [deploy/Caddyfile](../deploy/Caddyfile)（單一主機名稱用 [deploy/Caddyfile.single-domain](../deploy/Caddyfile.single-domain)）。

- 自動憑證：DNS 已指向本機且外部連得到 80／443 時，不需其他設定，憑證自動申請與更新（保存在 `caddy_data` volume）。
- 使用機關自己的憑證：在**第一次啟動前**放進第 4 節建立的 `deploy/certs/`（已被 `.gitignore` 忽略），並在 `.env` 加入下列一行；
  更新憑證後執行 `docker compose restart proxy`。目錄若不存在，Docker 會在啟動時以 root 建立，屆時需 `sudo chown "$USER" deploy/certs`。
  目錄權限 `700`、檔案 `600` 即可（內附的 Caddy 以容器內的 root 讀取；Docker 採 rootless 或 userns-remap 時，須讓對應的帳號可讀）。

  ```text
  CADDY_TLS=tls /certs/fullchain.pem /certs/privkey.pem
  ```

- 需要修改 Caddyfile 時，不要直接改版控中的檔案（日後 `git pull` 會因本機修改而拒絕更新）。複製一份到 `deploy/local/`（不進版控）再改；
  單一主機名稱時複製 `deploy/Caddyfile.single-domain`：

  ```bash
  mkdir -p deploy/local && cp deploy/Caddyfile deploy/local/Caddyfile
  sed -i '/^CADDYFILE=/d' .env && echo 'CADDYFILE=./deploy/local/Caddyfile' >> .env
  docker compose up -d --force-recreate proxy        # 之後每次修改也執行這一行
  ```

### 方式二：主機既有的 nginx

1. 把 `.env` 的 `COMPOSE_PROFILES=proxy` 改為 `COMPOSE_PROFILES=`（不啟動 Caddy）。
2. 複製 [deploy/nginx.conf.example](../deploy/nginx.conf.example)（方式 A、C）或
   [deploy/nginx.single-domain.conf.example](../deploy/nginx.single-domain.conf.example)（方式 B，單一主機名稱）到
   `/etc/nginx/conf.d/aidflow.conf`，修改網域與憑證路徑。方式 C 把檔中的 `api.aidflow.example.gov.tw` 換成 API 主機名稱。
3. `sudo nginx -t && sudo systemctl reload nginx`。

### 前方還有 WAF、負載平衡器或其他代理時

- Caddy：依上述方式複製一份 Caddyfile，取消 `trusted_proxies` 與 `trusted_proxies_strict` **兩行**的註解並填入該設備的位址。
- nginx：取消 `set_real_ip_from`、`real_ip_header`、`real_ip_recursive` 的註解並填入該設備的位址。
- 該設備必須把訪客位址附加（或覆寫）到 `X-Forwarded-For`，本文上限也要在 25 MB 以上。
- 該設備**不可快取** HTML 頁面與 API（`/v1/*`）的回應，也不要改寫 `Cache-Control`；只有 `/_next/static/` 可以快取（檔名含雜湊）。
  快取了舊版頁面時，升級後該頁會載入已不存在的程式檔。

未設定時所有訪客會被視為同一個來源、共用頻率限制。另外，Docker 預設網路沒有 IPv6：訪客以 IPv6 連到容器型代理時，來源會變成 Docker 閘道位址，
請不要發布 AAAA 紀錄，或改用主機上的 nginx。安裝後務必做「8. 健康檢查」的來源位址確認。

## 6. 啟動

```bash
docker compose config -q            # 檢查設定，沒有輸出即正常
docker compose up -d --build        # 第一次約 5–15 分鐘
docker compose ps                   # db、api、web 應為 healthy，proxy 為 Up
docker compose logs api | grep 部署設定提醒     # 逐項檢視；剛安裝時只應有 INITIAL_ADMIN_PASSWORD 一項
```

資料表由 API 啟動時自動建立與升級。API 只能執行**一個**實例（頻率限制等狀態在行程記憶體內），不要以 `--scale` 增加。

## 7. 第一次登入與帳號

1. 讀取初始密碼（只在自己的終端機）：`grep ^INITIAL_ADMIN_ .env`
2. 開啟 `https://<網域>/console`，以初始帳號登入。系統會要求先變更密碼，變更前其他功能一律無法使用。
3. 清空初始密碼並套用：

   ```bash
   sed -i 's/^INITIAL_ADMIN_PASSWORD=.*/INITIAL_ADMIN_PASSWORD=/' .env
   docker compose up -d
   ```

4. 到「帳號管理」（`/console/users`）建立帳號，一人一帳號，不共用：

   | 角色 | 可做的事 |
   | --- | --- |
   | 承辦審核人員 | 審核分流、EMIC 登錄、處理紀錄、民間處理確認、查閱通報者聯絡資料 |
   | 業務主管 | 全部權限，含帳號、平台、LINE 設定、稽核紀錄 |
   | 系統管理者 | 帳號、平台、LINE 設定、稽核紀錄；不可審核案件、不可查閱聯絡資料 |

   至少保留**兩個**可管理帳號的人（系統管理者或業務主管）：忘記密碼只能由另一位重設。
5. 建立第一個災害平台：「建立平台」（`/console/new`）輸入災害名稱、確認災害類型與縣市鄉鎮。選「建立後立即公開」時，
   民眾網址為 `https://<網域>/p/{slug}`，並出現在首頁；存成草稿則可稍後在災害平台清單（`/console`）發布。
6. LINE（選用）：在 LINE Developers 建立 Messaging API channel，把權杖與密鑰填入 `.env` 後 `docker compose up -d`；
   Webhook URL 填 `<API 網址>/v1/line/webhook`（需外部可連、憑證有效）並按 Verify；再到平台頁「LINE 通知」分頁依步驟綁定群組並發送測試訊息。

## 8. 健康檢查

```bash
W=https://aidflow.example.gov.tw; A=https://api.aidflow.example.gov.tw     # 單一主機名稱時 A=$W
curl -s $A/v1/health                                      # {"status":"ok","service":"aidflow-api"}（程序存活）
curl -s $A/v1/ready                                       # {"status":"ready","service":"aidflow-api"}（含資料庫）
curl -s -o /dev/null -w '%{http_code}\n' $A/v1/platforms    # 401：後台需登入
curl -s -o /dev/null -w '%{http_code}\n' $W/p/no-such-slug  # 404
curl -sI $W/ | grep -i content-security-policy            # connect-src 須含 $A
curl -s $W/.well-known/security.txt                       # 貴機關的聯絡方式；SECURITY_CONTACT 留空時為 404
curl -s -o /dev/null -w '%{http_code}\n' $A/openapi.json    # 404：正式模式不提供 API 文件
```

監控：定期查 `$A/v1/ready`（200；資料庫無法使用或版本與程式要求不符時 503，逾時也視為異常）與 `$W/robots.txt`（200），另監看磁碟空間與憑證到期日。
`$A/v1/health`、`$W` 的頁面與 api、web 容器的 HEALTHCHECK 只代表程序存活，資料庫中斷時**仍是正常**；資料庫另看
`docker compose ps db` 的 healthy 狀態。

人工確認：

- 送出一筆附照片的測試通報，後台看得到通報與照片；測試平台完成後下架並刪除。
- **來源位址**：從兩個不同網路各登入一次（成功或失敗皆可），「稽核紀錄」應顯示兩個不同且正確的 IP；
  再以 `curl -H 'X-Forwarded-For: 1.2.3.4'` 嘗試登入一次，紀錄**不可**出現 `1.2.3.4`。
- 瀏覽器主控台沒有 Content Security Policy 或 CORS 錯誤。
- 從外部掃描伺服器，只有 80、443 開放（Docker 發布的連接埠不受 ufw 限制，請以實際掃描為準）。

## 9. 備份與還原

三樣都要備份，缺一不可：

| 項目 | 內容 |
| --- | --- |
| 資料庫 | 通報、案件、帳號、稽核紀錄 |
| 照片（`media_data` volume） | 民眾與承辦上傳的照片 |
| `.env` | 特別是 **`DATA_ENCRYPTION_KEY`** 與 `REPORTER_HASH_SALT`。沒有金鑰，備份中的聯絡資料無法解密。與資料庫備份**分開**、以離線或機關的密鑰保管方式存放 |

先建立只有維運人員能存取的備份目錄（只需一次）：

```bash
sudo install -d -m 700 -o "$USER" /var/backups/aidflow
```

存成 `/usr/local/bin/aidflow-backup`（`chmod 700`）：

```bash
#!/usr/bin/env bash
set -euo pipefail
umask 077
cd /opt/aidflow
D=/var/backups/aidflow/$(date +%Y%m%d-%H%M%S); mkdir -p -m 700 "$D"
docker compose exec -T db pg_dump -U resqlink -d resqlink -Fc > "$D/db.dump"
docker compose exec -T api tar -C /app/media -czf - . > "$D/media.tar.gz"
docker compose exec -T db pg_restore --list < "$D/db.dump" > /dev/null && gzip -t "$D/media.tar.gz" && echo "backup ok: $D"
```

以同一位維運人員的 `crontab -e` 排入每日執行（災害期間建議每小時）：

```cron
30 2 * * * /usr/local/bin/aidflow-backup >> /var/backups/aidflow/backup.log 2>&1
```

備份完成後複製到另一台主機，並依機關的保存規定刪除舊備份。備份含個資，需加密或限制存取。

還原（新主機先完成第 2–4 節，但使用**備份的 `.env`**，不要重新產生密鑰）：

```bash
cd /opt/aidflow
D=/var/backups/aidflow/<備份目錄>
docker compose stop proxy web api       # 沒有使用 Caddy 時省略 proxy
docker compose up -d --wait db
docker compose exec -T db dropdb -U resqlink --if-exists --force resqlink      # 刪除目前的資料庫內容
docker compose exec -T db createdb -U resqlink resqlink
docker compose exec -T db pg_restore -U resqlink -d resqlink --no-owner --exit-on-error < "$D/db.dump"
docker compose up -d --build
docker compose exec -T api tar -C /app/media -xzf - < "$D/media.tar.gz"
```

還原後登入後台，開啟一筆留有聯絡資料的通報，確認可正常顯示。請至少演練一次。

## 10. 升級

```bash
cd /opt/aidflow
# 1. 先做一次備份（第 9 節），並記下目前版本（與備份放在一起，退回舊版時需要）
OLD=$(git rev-parse HEAD); echo "$OLD"
git status --short            # 應沒有輸出；有的話表示改到版控中的檔案，先移到 deploy/local/ 或 .env
umask 022
# 2. 取得新版並檢視 .env.example 與本手冊的變更
git pull --ff-only
git diff "$OLD" HEAD -- .env.example docs/INSTALL.md deploy/        # 有自己的 Caddyfile／nginx 設定時一併比對
# 3. 更新映像檔並重新啟動（資料庫結構由 API 自動升級）
docker compose pull --ignore-buildable
docker compose build --pull
docker compose up -d
docker compose ps
```

- 退回舊版：`git checkout <舊版提交>`、依第 9 節還原升級前的備份、`docker compose up -d --build`。資料庫結構不會自動降版，只退程式而不還原資料庫並不安全。
  此時 git 不在任何分支上（detached HEAD），下次升級前先 `git checkout main`。
- 作業系統與間接相依套件的安全更新在建置時套用。沒有新版程式時，建議每月以 `docker compose build --pull --no-cache` 重建一次再 `docker compose up -d`（有快取時更新步驟會被略過）。
- PostgreSQL 停留在 16.x；跨主版本升級須另以 dump／restore 進行。
- 清除舊映像檔：`docker image prune`。**不要**執行 `docker compose down -v` 或 `docker volume prune`，會刪除資料庫與照片。

## 11. 紀錄

| 內容 | 位置 |
| --- | --- |
| API、前端、資料庫、Caddy | `docker compose logs -f --tail 200 api`（或 `web`、`db`、`proxy`）。每個容器最多保留 10 個 20 MB 的檔案 |
| nginx | `/var/log/nginx/aidflow.access.log`、`/var/log/nginx/error.log` |
| 操作稽核（登入、帳號、個資查閱、審核、設定） | 資料庫；後台「稽核紀錄」（`/console/audit`）查詢 |
| 通知發送結果 | 平台頁「LINE 通知」分頁 |

代理的存取紀錄含訪客 IP，屬個人資料，請依機關規定限制存取與保存期限。需要集中保存時，把 Docker 的紀錄驅動改為機關的 syslog 或紀錄平台。

## 12. 常見維運

**帳號被鎖定**：連續登入失敗 5 次鎖定 15 分鐘。由另一位管理者在「帳號管理」重設密碼，或在伺服器上：

```bash
docker compose exec api python -m app.cli.unlock_user --list
docker compose exec api python -m app.cli.unlock_user <帳號>      # 寫入稽核紀錄
```

| 狀況 | 處理 |
| --- | --- |
| API 一直重新啟動 | `docker compose logs api`：「不安全的部署設定，已停止啟動」會列出缺少的設定 |
| 無法登入、沒有任何帳號 | 初始密碼不符合規則時不會建立帳號，原因在 `docker compose logs api`；更正後 `docker compose up -d` |
| 頁面顯示「無法連線到 API」 | 檢查 `NEXT_PUBLIC_API_BASE_URL`、API 網域的 DNS 與憑證、`CORS_ORIGINS`；改過前端變數要 `docker compose up -d --build web` |
| 照片上傳失敗（413） | 前方代理或 WAF 的本文上限過小；單張照片上限 8 MB |
| 很多人同時收到「操作太頻繁」 | 來源位址判定錯誤（第 5、8 節），或調高對應的 `RATE_LIMIT_*` |
| API 連不到資料庫（密碼錯誤） | `POSTGRES_PASSWORD` 與第一次啟動時不同；改回原值，或在資料庫內以 `ALTER ROLE` 更改 |

示範模式：正式環境保持 `DEMO_MODE=false`。教育訓練請另外安裝一套（不同主機、不同資料庫），不要在收真實通報的系統上開啟。
