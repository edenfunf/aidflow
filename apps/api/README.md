# AidFlow API

使用 Python 3.11 以上版本及 PostgreSQL。下列指令從原始碼包根目錄執行。測試會寫入及清除資料，請用全新的本機測試資料庫。

```sh
python -m venv .venv
. .venv/bin/activate
python -m pip install -r apps/api/requirements-dev.txt
export ENVIRONMENT=development
export DATABASE_URL=postgresql+psycopg:///aidflow_test
createdb aidflow_test
python scripts/check_contract.py
python scripts/validate_schemas.py
cd apps/api
alembic upgrade head
python -m pytest -q
python -m uvicorn main:app --host 127.0.0.1 --port 8000
```

開發環境可在 `/docs` 查看互動文件。`GET /v1/health` 檢查程序，`GET /v1/ready` 檢查資料庫和遷移版本。API 定義見 `openapi/openapi.json`。啟用帳號驗證時，可在第一次啟動前從安全來源設定 `INITIAL_ADMIN_PASSWORD`，帳號建立後從環境移除。不要將測試服務或測試帳號對外開放。

## 公開服務

公開部署須設定 `ENVIRONMENT=production`、`PUBLIC_DEPLOYMENT=true`、`AUTH_REQUIRED=true`、`AUTH_FORCE_PASSWORD_CHANGE=true`、`DEMO_MODE=false` 和 `RATE_LIMIT_ENABLED=true`。獨立產生並妥善保存 `AUTH_SECRET`、`DATA_ENCRYPTION_KEY` 與 `REPORTER_HASH_SALT`，例如各自執行 `openssl rand -hex 32`。保留既有部署的金鑰，更新前備份資料庫及媒體檔並測試還原。`WEB_PUBLIC_BASE_URL`、`API_PUBLIC_BASE_URL` 及 `CORS_ORIGINS` 需使用實際 HTTPS 來源。只在可信任代理覆寫來源位址且後端無法直接對外存取時，開啟 `TRUST_FORWARDED_FOR`。正式部署前須以外部網路確認 HTTPS、來源限制、流量限制、帳號權限及告警。

本包僅含程式與合成樣本。請閱讀根目錄的 `SECURITY.md`、`SECURITY_AND_LIMITATIONS.md` 和 `LICENSE`。MIT 授權不涵蓋外部資料供應商、地圖及第三方服務的獨立使用條款。
