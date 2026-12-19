import asyncio
import logging
import secrets
from contextlib import asynccontextmanager, suppress
from datetime import datetime, timezone
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.openapi.docs import get_swagger_ui_html
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.routing import APIRoute
from pydantic import BaseModel
from sqlalchemy import and_, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from forge_backend.api.auth_router import router as auth_router
from forge_backend.api.dependencies import current_user, identity_user, owner_only
from forge_backend.api.openapi_contracts import apply_openapi_contracts
from forge_backend.docs_ui import SWAGGER_CSS
from forge_backend.api.account_settings import router as account_settings_router
from forge_backend.api.router import router
from forge_backend.api.phone_router import router as phone_router
from forge_backend.api.aurora_selected_phone_cache import router as aurora_selected_phone_cache_router
from forge_backend.api.wa_router import router as wa_router
from forge_backend.api.key_pool_router import router as key_pool_router
from forge_backend.api.lead_scoring_router import router as lead_scoring_router
from forge_backend.api.cascade_router import router as cascade_router
from forge_backend.api.ai_draft_router import router as ai_draft_router
from forge_backend.api.voice_agent_router import router as voice_agent_router
from forge_backend.api.live_router import router as live_router
from forge_backend.api.reps_router import router as reps_router
from forge_backend.api.scanner_router import router as scanner_router
from forge_backend.api.ui_router import router as ui_router
from forge_backend.api.email_campaign_router import router as email_campaign_router
from forge_backend.core.config import settings
from forge_backend.services import aurora_phone_inventory
from forge_backend.core.database import db_session, get_session_factory, set_request_context
from forge_backend.core.request_security import enforce_json_content_type, enforce_rate_limit
from forge_backend.models import EmailCampaign, Organization, SmsCampaign
from forge_backend.models.cascade_entities import CascadeRun
from forge_backend.services.auto_send_cascade import advance_cascade
from forge_backend.services.campaign_engine import enqueue_next_recipient
from forge_backend.services.email_campaign_engine import enqueue_next_email_recipient
from forge_backend.services.inbound_sync import run_inbound_cycle, sync_inbound_email
from forge_backend.services.private_campaigns import run_private_campaign_cycle
from forge_backend.api.private_campaign_router import router as private_campaign_router
from forge_backend.services.whatsapp_enrichment import enrich_pending_whatsapp_leads

# Incoming replies matter within a minute, not a second, and each cycle talks
# to a phone over Bluetooth and to every mailbox over IMAP.
INBOUND_POLL_SECONDS = 30
log = logging.getLogger(__name__)


async def active_organization_ids() -> list[str]:
    async with get_session_factory()() as session:
        await set_request_context(session, system_job=True)
        return list((await session.scalars(
            select(Organization.id).where(Organization.active.is_(True)).order_by(Organization.id)
        )).all())


async def validate_database_security() -> None:
    if settings.env != "production" and not settings.instance_id:
        return
    async with get_session_factory()() as session:
        row = (await session.execute(text(
            "select r.rolsuper, r.rolbypassrls, r.rolcreaterole, r.rolcreatedb, r.rolreplication from pg_roles r where r.rolname = current_user"
        ))).one()
        if settings.instance_id:
            identity = (await session.execute(text("select current_database() as db, current_user as username"))).one()
            if identity.db != f"iphonelink_{settings.instance_id}_test" or identity.username != f"crm_{settings.instance_id}":
                raise RuntimeError("Database connection does not match the installation identity")
            unsafe = await session.scalar(text("""select exists (
                select 1 from pg_roles r where r.rolname <> current_user and
                pg_has_role(current_user, r.oid, 'MEMBER')
            ) or exists (
                select 1 from pg_database d where d.datname ~ '^iphonelink_[a-f0-9]{24}_test$'
                and d.datname <> current_database() and has_database_privilege(current_user, d.oid, 'CONNECT')
            ) or exists (
                select 1 from pg_roles r where r.rolname ~ '^crm_[a-f0-9]{24}$'
                and r.rolname <> current_user and has_database_privilege(r.oid, current_database(), 'CONNECT')
            )"""))
            if unsafe:
                raise RuntimeError("Installation database role has unsafe inherited privileges or cross-installation access")
        if any((row.rolsuper, row.rolbypassrls, row.rolcreaterole, row.rolcreatedb, row.rolreplication)):
            raise RuntimeError(
                "FORGE_DATABASE_URL must use a restricted PostgreSQL runtime role without superuser, BYPASSRLS, role creation, database creation, or replication privileges"
            )


def running_campaign_query():
    return select(SmsCampaign).where(SmsCampaign.state == "running")


async def campaign_scheduler(*, email_only: bool = False) -> None:
    while True:
        try:
            organization_ids = await active_organization_ids()
        except asyncio.CancelledError:
            raise
        except Exception:
            log.warning("campaign_scheduler failed to list organizations", exc_info=True)
            organization_ids = []
        for organization_id in organization_ids:
            try:
                async with get_session_factory()() as session:
                    await set_request_context(session, organization_id=organization_id)
                    ids = [] if email_only else list((await session.scalars(running_campaign_query().with_only_columns(SmsCampaign.id)
                        .order_by(SmsCampaign.created_at))).all())
                    await session.commit()
                    for campaign_id in ids:
                        try:
                            campaign = await session.scalar(running_campaign_query()
                                .where(SmsCampaign.id == campaign_id).with_for_update(skip_locked=True)
                                .execution_options(populate_existing=True))
                            if campaign is not None:
                                await enqueue_next_recipient(session, campaign)
                            await session.commit()
                        except asyncio.CancelledError:
                            raise
                        except Exception:
                            await session.rollback()
                            log.warning("campaign_scheduler: org=%s campaign %s failed", organization_id, campaign_id, exc_info=True)
                    email_ids = list((await session.scalars(select(EmailCampaign.id).where(
                        EmailCampaign.state == "running").order_by(EmailCampaign.created_at))).all())
                    await session.commit()
                    for campaign_id in email_ids:
                        try:
                            campaign = await session.scalar(select(EmailCampaign).where(
                                EmailCampaign.id == campaign_id, EmailCampaign.state == "running")
                                .with_for_update(skip_locked=True).execution_options(populate_existing=True))
                            if campaign is not None:
                                await enqueue_next_email_recipient(session, campaign)
                            await session.commit()
                        except asyncio.CancelledError:
                            raise
                        except Exception:
                            await session.rollback()
                            log.warning("email_campaign_scheduler: org=%s campaign %s failed", organization_id, campaign_id, exc_info=True)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.warning("campaign_scheduler cycle failed for org=%s", organization_id, exc_info=True)
        await asyncio.sleep(2.5)


async def cascade_scheduler() -> None:
    while True:
        try:
            organization_ids = await active_organization_ids()
        except asyncio.CancelledError:
            raise
        except Exception:
            log.warning("cascade_scheduler failed to list organizations", exc_info=True)
            organization_ids = []
        for organization_id in organization_ids:
            try:
                async with get_session_factory()() as session:
                    await set_request_context(session, organization_id=organization_id)
                    ids = list((await session.scalars(select(CascadeRun.id).where(CascadeRun.outcome.is_(None)))).all())
                    await session.commit()
                    for run_id in ids:
                        try:
                            run = await session.scalar(select(CascadeRun).where(CascadeRun.id == run_id,
                                CascadeRun.outcome.is_(None)).with_for_update(skip_locked=True)
                                .execution_options(populate_existing=True))
                            if run is not None:
                                await advance_cascade(session, run)
                            await session.commit()
                        except asyncio.CancelledError:
                            raise
                        except Exception:
                            await session.rollback()
                            log.warning("cascade_scheduler: org=%s run %s failed", organization_id, run_id, exc_info=True)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.warning("cascade_scheduler cycle failed for org=%s", organization_id, exc_info=True)
        await asyncio.sleep(5)


async def inbound_scheduler() -> None:
    while True:
        try:
            organization_ids = await active_organization_ids()
        except asyncio.CancelledError:
            raise
        except Exception:
            log.warning("inbound_scheduler failed to list organizations", exc_info=True)
            organization_ids = []
        for organization_id in organization_ids:
            try:
                async with get_session_factory()() as session:
                    await set_request_context(session, organization_id=organization_id)
                    await run_inbound_cycle(session)
                    try:
                        result = await enrich_pending_whatsapp_leads(session)
                        await session.commit()
                    except asyncio.CancelledError:
                        raise
                    except Exception:
                        await session.rollback()
                        log.warning("WhatsApp automatic sweep failed for org=%s", organization_id, exc_info=True)
                    else:
                        if result["checked"]:
                            log.info("WhatsApp automatic sweep org=%s checked=%s found=%s", organization_id, result["checked"], result["found"])
                await run_private_campaign_cycle(organization_id)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.warning("inbound_scheduler cycle failed for org=%s", organization_id, exc_info=True)
        await asyncio.sleep(INBOUND_POLL_SECONDS)


async def aurora_mail_scheduler() -> None:
    while True:
        try:
            organization_ids = await active_organization_ids()
        except asyncio.CancelledError:
            raise
        except Exception:
            log.warning("Aurora receive-only mail sync failed to list organizations", exc_info=True)
            organization_ids = []
        for organization_id in organization_ids:
            try:
                async with get_session_factory()() as session:
                    await set_request_context(session, organization_id=organization_id)
                    await sync_inbound_email(session)
                    await session.commit()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.warning("Aurora receive-only mail sync failed for org=%s", organization_id, exc_info=True)
        await asyncio.sleep(INBOUND_POLL_SECONDS)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    await validate_database_security()
    tasks: list[asyncio.Task] = []
    if settings.background_tasks_enabled:
        tasks = [
            asyncio.create_task(campaign_scheduler(), name="campaign-scheduler"),
            asyncio.create_task(inbound_scheduler(), name="inbound-scheduler"),
            asyncio.create_task(cascade_scheduler(), name="cascade-scheduler"),
        ]
        if aurora_phone_inventory.enabled():
            tasks.append(asyncio.create_task(aurora_phone_inventory.run_inventory(), name="aurora-phone-inventory"))
    else:
        log.warning("Aurora background jobs disabled by configuration")
        if settings.aurora_email_campaigns_enabled:
            tasks.append(asyncio.create_task(campaign_scheduler(email_only=True), name="aurora-email-campaigns"))
        if settings.aurora_email_autosync_enabled:
            tasks.append(asyncio.create_task(aurora_mail_scheduler(), name="aurora-email-only"))
    _app.state.background_tasks = list(tasks)
    _app.state.background_task_names = [task.get_name() for task in tasks]
    try:
        yield
    finally:
        for task in tasks:
            task.cancel()
        if tasks:
            results = await asyncio.gather(*tasks, return_exceptions=True)
            for task, outcome in zip(tasks, results):
                if isinstance(outcome, Exception) and not isinstance(outcome, asyncio.CancelledError):
                    log.warning("Background task %s raised during shutdown", task.get_name(), exc_info=outcome)
        _app.state.background_tasks = []
        _app.state.background_task_names = []


app = FastAPI(title="Forge CRM Backend", version="0.9.1", docs_url=None, redoc_url=None, lifespan=lifespan)

_DOCS_ASSETS = Path(__file__).resolve().parent / "docs_assets"
_PUBLIC_UNQUOTA_PATHS = {"/health", "/ready", "/openapi.json", "/docs"}
_AUTH_CALLS = {current_user, identity_user, owner_only}


class HealthOut(BaseModel):
    status: str
    service: str
    version: str


class ReadyOut(HealthOut):
    database: str


class ErrorDetail(BaseModel):
    detail: str | list | dict


def _dependant_requires_auth(dependant) -> bool:
    stack = [dependant]
    while stack:
        current = stack.pop()
        if getattr(current, "call", None) in _AUTH_CALLS:
            return True
        stack.extend(getattr(current, "dependencies", []) or [])
    return False


def _iter_route_contexts():
    for route in app.routes:
        if isinstance(route, APIRoute):
            yield route.path, route.methods or [], route.dependant
            continue
        contexts = getattr(route, "effective_route_contexts", None)
        if contexts is None:
            continue
        for context in contexts():
            if getattr(context, "dependant", None) is None:
                continue
            yield context.path, context.methods or [], context.dependant


def _custom_openapi():
    if app.openapi_schema:
        return app.openapi_schema
    schema = FastAPI.openapi(app)
    components = schema.setdefault("components", {})
    components.setdefault("schemas", {})
    components["schemas"]["ErrorDetail"] = {
        "title": "ErrorDetail",
        "type": "object",
        "properties": {"detail": {"description": "Error detail returned by the API"}},
        "required": ["detail"],
    }
    components["securitySchemes"] = {
        "HTTPBearer": {
            "type": "http",
            "scheme": "bearer",
            "bearerFormat": "JWT",
            "description": "Signed CRM session token in the Authorization header.",
        },
        "SessionCookie": {
            "type": "apiKey",
            "in": "cookie",
            "name": settings.session_cookie_name,
            "description": "HttpOnly CRM session cookie issued by /api/v1/auth/login.",
        },
    }
    auth_paths = {
        (path, method.lower())
        for path, methods, dependant in _iter_route_contexts()
        if _dependant_requires_auth(dependant)
        for method in methods
    }
    for path, operations in schema.get("paths", {}).items():
        for method, operation in operations.items():
            if method not in {"get", "post", "put", "patch", "delete", "options", "head"}:
                continue
            responses = operation.setdefault("responses", {})
            if (path, method) in auth_paths or (
                path.startswith("/api/v1/") and path not in {
                    "/api/v1/auth/login", "/api/v1/auth/logout",
                    "/api/v1/auth/bridge/start", "/api/v1/auth/bridge/poll",
                    "/api/v1/email/tracking/{token}.gif",
                }
            ):
                operation["security"] = [{"HTTPBearer": []}, {"SessionCookie": []}]
                responses.setdefault("401", {
                    "description": "Sign in required or session expired",
                    "content": {"application/json": {"schema": {"$ref": "#/components/schemas/ErrorDetail"}}},
                })
                responses.setdefault("403", {
                    "description": "Authenticated but not permitted for this organization or action",
                    "content": {"application/json": {"schema": {"$ref": "#/components/schemas/ErrorDetail"}}},
                })
    apply_openapi_contracts(schema)
    app.openapi_schema = schema
    return schema


app.openapi = _custom_openapi


@app.get("/docs", include_in_schema=False)
async def swagger_docs(request: Request) -> HTMLResponse:
    nonce = getattr(request.state, "csp_nonce", secrets.token_urlsafe(16))
    html = get_swagger_ui_html(
        openapi_url="/openapi.json",
        title=f"{app.title} docs",
        swagger_js_url="/docs/assets/swagger-ui-bundle.js",
        swagger_css_url="/docs/assets/swagger-ui.css",
        swagger_favicon_url="data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==",
    )
    body = html.body.decode("utf-8").replace("<script>", f'<script nonce="{nonce}">')
    return HTMLResponse(body)


@app.get("/docs/assets/{asset_name}", include_in_schema=False)
async def swagger_assets(asset_name: str):
    if asset_name == "swagger-ui.css":
        return HTMLResponse(SWAGGER_CSS, media_type="text/css")
    if asset_name != "swagger-ui-bundle.js":
        raise HTTPException(404, "Documentation asset not found")
    path = _DOCS_ASSETS / asset_name
    if not path.is_file():
        raise HTTPException(404, "Documentation asset not found")
    return FileResponse(path, media_type="application/javascript")


@app.exception_handler(RequestValidationError)
async def validation_error_without_raw_input(_request: Request, exc: RequestValidationError) -> JSONResponse:
    # FastAPI's default handler echoes the submitted value back in each
    # error's "input" field -- fine for an ordinary field, but a request
    # body can legitimately carry a raw secret (an API key being added to
    # the key pool, a password) that fails a length/format check. Strip it
    # so a rejected secret never lands in a response body, browser devtools,
    # or a proxy's access log.
    errors = [{k: v for k, v in error.items() if k != "input"} for error in exc.errors()]
    return JSONResponse(status_code=422, content={"detail": jsonable_encoder(errors)})


@app.get("/health", response_model=HealthOut)
async def health():
    return {"status": "ok", "service": "forge-crm-backend", "version": "0.9.1"}


@app.get("/ready", response_model=ReadyOut)
async def ready(db: AsyncSession = Depends(db_session)):
    await db.execute(text("select 1"))
    return {"status": "ready", "service": "forge-crm-backend", "database": "reachable", "version": "0.9.1"}




@app.middleware("http")
async def security_guard(request, call_next):
    if request.url.path.startswith("/instance/"):
        prefix = f"/instance/{settings.instance_id}"
        if not settings.instance_id or not request.url.path.startswith(prefix + "/api/v1/"):
            return JSONResponse(status_code=404, content={"detail": "Installation not found"})
        request.scope["path"] = request.scope["path"][len(prefix):]
        if request.scope.get("raw_path") is not None:
            request.scope["raw_path"] = request.scope["raw_path"][len(prefix):]
    path = request.url.path
    request.state.csp_nonce = secrets.token_urlsafe(16)
    try:
        # Rule 25 keeps bounded request security. Target 70 removed the
        # independent global quota as a business restriction, while the
        # historical disposition retained abuse safeguards. Health, readiness
        # and documentation stay reachable so operational checks are not
        # denied by ordinary shared-client traffic.
        if path not in _PUBLIC_UNQUOTA_PATHS and not path.startswith("/docs/"):
            enforce_rate_limit(request)
        enforce_json_content_type(request)
    except HTTPException as exc:
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})
    response = await call_next(request)
    if path.startswith(("/api/v1/mailboxes", "/api/v1/ui/email", "/api/v1/communications/email")):
        response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "SAMEORIGIN"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
    script_src = "'self'"
    if path == "/docs" or path.startswith("/docs/"):
        script_src = f"'self' 'nonce-{request.state.csp_nonce}'"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; "
        f"script-src {script_src}; "
        "style-src 'self' 'unsafe-inline'; "
        "font-src 'self' data:; "
        "img-src 'self' data: blob:; "
        "connect-src 'self'; worker-src 'self' blob:; frame-src 'self' blob:; frame-ancestors 'self'; object-src 'none'; base-uri 'self'"
    )
    return response


# Registered last so it wraps security_guard: a rate-limited or unsupported
# content-type rejection still carries the CORS headers the browser needs to
# read the error body.
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.origin_list,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
    allow_headers=["Content-Type", "Authorization", "X-Organization-ID", "Idempotency-Key", "X-CRM-Passive", "X-Work-Account-ID"],
)

app.include_router(account_settings_router)
app.include_router(auth_router)
app.include_router(router)
app.include_router(phone_router)
app.include_router(aurora_selected_phone_cache_router)
app.include_router(wa_router)
app.include_router(key_pool_router)
app.include_router(lead_scoring_router)
app.include_router(cascade_router)
app.include_router(ai_draft_router)
app.include_router(voice_agent_router)
app.include_router(live_router)
app.include_router(reps_router)
app.include_router(scanner_router)
app.include_router(ui_router)
app.include_router(email_campaign_router)
app.include_router(private_campaign_router)
