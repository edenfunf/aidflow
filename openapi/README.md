# OpenAPI

`openapi.json` 是 AidFlow API 的完整合約（由 FastAPI 產生）。重新匯出：

```bash
python -m pip install -r apps/api/requirements-dev.txt
python scripts/check_contract.py --write
python scripts/check_contract.py
python scripts/validate_schemas.py
```

公開端點位於 `/v1/public/*`（免登入）；`/v1/health`、`/v1/ready` 與 `/v1/line/webhook`（LINE 簽章驗證）亦免登入。
其餘政府管理後台端點需 `Authorization: Bearer <token>`（`POST /v1/auth/login` 取得），並依角色授權。
排程或整合程式一律以帳號登入取得權杖；系統不提供具全部權限的服務金鑰。
