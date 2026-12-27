from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.openapi.utils import get_openapi
from fastapi.responses import JSONResponse
from sqlalchemy.exc import DataError, SQLAlchemyError

from app.core.config import settings
from app.core.http_edge import (
    GENERIC_ERROR,
    JsonEscapeMiddleware,
    RequestGuardMiddleware,
    SecurityHeadersMiddleware,
    SlowRequestLogMiddleware,
    UnhandledErrorMiddleware,
    validation_error_response,
)
from app.core.memory import keep_large_blocks_out_of_arenas
from app.db.database import SessionLocal
from app.routers import auth, cases, demo, health, line, modules, platforms, public
from app.services import auth_service
from app.utils.logsafe import error_trace, log_safe

logger = logging.getLogger("aidflow")

keep_large_blocks_out_of_arenas()

_problems = settings.startup_problems()
if _problems:
    raise RuntimeError(
        "不安全的部署設定，已停止啟動（ENVIRONMENT=" + settings.ENVIRONMENT + "）：\n  - "
        + "\n  - ".join(_problems)
    )


for _note in settings.startup_warnings():
    # legal but risky outside development: say so, keep booting
    logger.warning("部署設定提醒（ENVIRONMENT=%s）：%s", log_safe(settings.ENVIRONMENT), _note)


@asynccontextmanager
async def lifespan(_: FastAPI):
    try:
        with SessionLocal() as db:
            created = auth_service.bootstrap_admin(db)
            if created:
                logger.info("created initial administrator account '%s' (must change password at first login)",
                            log_safe(created.username))
            # No pruning of generated platforms here: starting the service never
            # deletes data. Demo housekeeping happens when a platform is created
            # (platform_service.prune_generated), with its guards and audit trail.
    except Exception as exc:  # noqa: BLE001
        # Deliberately broad: creating the first administrator is housekeeping,
        # and whatever goes wrong in it must not keep a running county service
        # from starting. Not swallowed — what failed, and where, is logged.
        logger.error("startup housekeeping failed; the service starts without it: %s", error_trace(exc))
    yield


app = FastAPI(
    lifespan=lifespan,
    title=settings.APP_NAME,
    version=settings.APP_VERSION,
    # the interactive API browser is a development aid, not a public surface
    docs_url="/docs" if settings.is_development else None,
    redoc_url="/redoc" if settings.is_development else None,
    openapi_url="/openapi.json" if settings.is_development else None,
    # No automatic "/path/" → "/path" redirect: behind the TLS proxy Starlette
    # builds its Location from the internal http:// scheme, and a 307 makes a
    # client re-send the body (a password, a citizen's report) in clear text.
    # No route is declared with a trailing slash; such a URL is simply 404.
    redirect_slashes=False,
    description=(
        "AidFlow 災情通報與處理平台：民眾通報 → 同地點聚合 → 承辦審核（上報 EMIC／民間可處理）→ "
        "處理進度公開。公開端點位於 /v1/public（免登入）；其餘為政府管理後台端點，需登入並依角色授權。"
    ),
)

if settings.cors_allow_all:
    logger.warning("CORS_ORIGINS contains a wildcard, which is not honoured: list the front-end origins instead")

# Middleware, innermost first — the last one added is the outermost layer.
# See app/core/http_edge.py for why the order matters.
app.add_middleware(RequestGuardMiddleware)
app.add_middleware(SlowRequestLogMiddleware)
app.add_middleware(UnhandledErrorMiddleware)
app.add_middleware(
    CORSMiddleware,
    # Explicit origins, methods and headers only. The web app authenticates
    # with a bearer token in the Authorization header and never with cookies,
    # so credentials are not allowed and no wildcard exists in any branch.
    allow_origins=settings.cors_origins_list,
    allow_credentials=False,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=[
        "Authorization", "Content-Type", "X-Client-Key", "X-Upload-Token",
        # fetch(…, {cache: "no-store"}) makes some browsers send these
        "Cache-Control", "Pragma",
    ],
    max_age=86400,
)
app.add_middleware(JsonEscapeMiddleware)
app.add_middleware(SecurityHeadersMiddleware)


app.include_router(health.router)
app.include_router(public.router)
app.include_router(auth.router)
app.include_router(modules.router)
app.include_router(platforms.router)
app.include_router(cases.router)
app.include_router(demo.router)
app.include_router(line.router)


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
    # 422 without echoing what was submitted (passwords, reporters' contact details)
    return validation_error_response(exc)


@app.exception_handler(DataError)
async def data_error_handler(request: Request, exc: DataError) -> JSONResponse:
    # The database refused a value it cannot store (a NUL character, a number
    # out of range, an invalid escape in JSON): that is the caller's input, not
    # a server fault. Starlette picks the most specific handler, so real
    # database failures still reach the SQLAlchemyError handler below.
    logger.warning("Unstorable input on %s %s (%s)", log_safe(request.method), log_safe(request.url.path),
                   exc.orig.__class__.__name__ if exc.orig is not None else "DataError")
    return JSONResponse(status_code=400, content={"detail": "Invalid parameter"})


@app.exception_handler(SQLAlchemyError)
async def sqlalchemy_exception_handler(request: Request, exc: SQLAlchemyError) -> JSONResponse:
    logger.error("Database error on %s %s: %s", log_safe(request.method), log_safe(request.url.path), error_trace(exc))
    # same body as any other internal error: the response does not say which layer failed
    return JSONResponse(status_code=500, content={"detail": GENERIC_ERROR})


def _custom_openapi() -> dict:
    if app.openapi_schema:
        return app.openapi_schema
    schema = get_openapi(title=app.title, version=app.version, description=app.description, routes=app.routes)
    schema.setdefault("components", {})["securitySchemes"] = {
        "BearerAuth": {
            "type": "http",
            "scheme": "bearer",
            "bearerFormat": "JWT",
            "description": "POST /v1/auth/login 取得權杖。/v1/public、/v1/health、/v1/ready 與 /v1/line/webhook 免登入。",
        },
    }
    schema["security"] = [{"BearerAuth": []}]
    # every operation can answer these; spelling them out keeps the published
    # contract complete
    schema.setdefault("components", {}).setdefault("schemas", {})["ErrorResponse"] = {
        "title": "ErrorResponse",
        "type": "object",
        "properties": {"detail": {"title": "Detail", "oneOf": [{"type": "string"}, {"type": "object"}]}},
        "required": ["detail"],
    }
    # the 422 body carries no ``input`` (see validation_error_response)
    validation = schema["components"]["schemas"].get("ValidationError")
    if isinstance(validation, dict):
        validation.get("properties", {}).pop("input", None)
    error_ref = {"content": {"application/json": {"schema": {"$ref": "#/components/schemas/ErrorResponse"}}}}
    common_errors = {
        "401": {"description": "未登入或權杖失效", **error_ref},
        "403": {"description": "角色沒有此操作權限", **error_ref},
        "429": {"description": "請求過於頻繁（頻率限制）", **error_ref,
                "headers": {"Retry-After": {"description": "建議等待秒數", "schema": {"type": "integer"}}}},
        "500": {"description": "伺服器內部錯誤", **error_ref},
    }
    public_errors = {k: v for k, v in common_errors.items() if k in ("429", "500")}
    for path, ops in schema.get("paths", {}).items():
        is_public = path.startswith("/v1/public") or path in ("/v1/health", "/v1/ready", "/v1/line/webhook", "/v1/auth/login")
        for method, op in ops.items():
            if method not in ("get", "post", "put", "patch", "delete"):
                continue
            responses = op.setdefault("responses", {})
            if is_public:
                op["security"] = []
            if path in ("/v1/public/media/{photo_id}", "/v1/photos/{photo_id}/file", "/v1/public/radar/{stamp}.{ext}"):
                media_types = ("image/png", "image/webp") if "/radar/" in path else ("image/jpeg", "image/png", "image/webp")
                responses["200"]["content"] = {
                    mime: {"schema": {"type": "string", "format": "binary"}} for mime in media_types
                }
                responses.setdefault("404", {"description": "找不到檔案", **error_ref})
            if path == "/v1/line/webhook":
                op["requestBody"] = {"required": True, "content": {"application/json": {"schema": {"type": "object"}}}}
                responses.setdefault("503", {"description": "未啟用 LINE", **error_ref})
            if path == "/v1/health":
                op["security"] = [{}, {"BearerAuth": []}]
            if path in ("/v1/auth/login", "/v1/line/webhook"):
                responses.setdefault("401", common_errors["401"])
            for param in op.get("parameters", []):
                if param["in"] == "header" and param["name"].lower() in ("x-upload-token", "x-line-signature"):
                    # Optional in FastAPI only to return the route's own 404 / 401 on omission.
                    param.update(required=True, schema={"type": "string", "maxLength": 128})
            if path == "/v1/public/reports/{report_id}/photos":
                responses.setdefault("404", {"description": "通報或上傳授權無效", **error_ref})
            if method in ("post", "patch", "put") and (
                path.startswith(("/v1/cases/", "/v1/platforms", "/v1/demo/"))
                or path.endswith(("/reports", "/community-report"))
            ):
                responses.setdefault("409", {"description": "資源狀態衝突，請重新確認", **error_ref})
            for code, body in (public_errors if is_public else common_errors).items():
                responses.setdefault(code, body)
    app.openapi_schema = schema
    return app.openapi_schema


app.openapi = _custom_openapi  # type: ignore[method-assign]


@app.get("/", include_in_schema=False)
def root() -> dict:
    return {"service": "aidflow-api", "health": "/v1/health"}
