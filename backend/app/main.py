from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from starlette.routing import Route

from app.core.borrowed import BorrowMiddleware
from app.core.cors import SplitCORSMiddleware
from app.core.viewer import ViewerMiddleware
from app.core.config import settings
from app.domains.access.router import router as access_router
from app.domains.ai.mcp_http import PATH as MCP_PATH, hosted as hosted_mcp
from app.domains.ai.oauth import router as oauth_router, well_known as oauth_well_known
from app.domains.ai.router import router as ai_router
from app.domains.applications.router import router as applications_router
from app.domains.archive.router import router as archive_router
from app.domains.audit import auto as _audit_auto  # noqa: F401 - registers the automatic audit trail
from app.domains.audit.router import router as audit_router
from app.domains.bulk.router import router as bulk_router
from app.domains.calendar.router import router as calendar_router
from app.domains.dashboard.router import router as dashboard_router
from app.domains.drive.router import router as drive_router
from app.domains.auth.router import router as auth_router
from app.domains.courses.router import router as courses_router
from app.domains.events.router import router as events_router
from app.domains.explorer.router import router as explorer_router
from app.domains.finance.router import router as finance_router
from app.domains.members.router import router as members_router
from app.domains.hierarchy.router import router as team_router
from app.domains.inventory.requests_router import router as inventory_requests_router
from app.domains.inventory.router import router as inventory_router
from app.domains.notifications.router import router as notifications_router
from app.domains.positions.router import router as positions_router
from app.domains.public.router import router as public_router
from app.domains.requests.router import router as requests_router
from app.domains.tasks.router import router as tasks_router
from app.domains.timeblocks.router import router as timeblocks_router
from app.domains.users.router import router as users_router



@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    from app.domains.finance import dues_jobs

    dues_jobs.start()  # daily dues notices + late reminders
    async with hosted_mcp.lifespan():
        yield


app = FastAPI(title="Organization Operations Portal", version="1.0.0", lifespan=lifespan)
app.add_middleware(BorrowMiddleware)
app.add_middleware(ViewerMiddleware)  # whose emails this response may show

app.add_middleware(
    SplitCORSMiddleware,  # the website: /api/public/* only, never with cookies
    portal_origins=[o for o in settings.cors_origins if o not in settings.public_site_origins],
    public_origins=settings.public_site_origins,
)

# Every domain mounts here as a sibling router sharing auth,
# users and the hierarchy permission layer.
for domain_router in (
    auth_router,
    access_router,
    users_router,
    tasks_router,
    requests_router,
    team_router,
    notifications_router,
    # inventory_requests_router's literal "/inventory/requests" path must be
    # registered before inventory_router's dynamic "/inventory/{item_id}", or
    # Starlette matches the dynamic route first and "requests" gets parsed as
    # an item_id.
    inventory_requests_router,
    inventory_router,
    events_router,
    courses_router,
    explorer_router,
    finance_router,
    members_router,
    applications_router,
    positions_router,
    audit_router,
    bulk_router,
    calendar_router,
    dashboard_router,
    archive_router,
    timeblocks_router,
    public_router,
    ai_router,
    oauth_router,
    drive_router,
):
    app.include_router(domain_router, prefix="/api")
app.include_router(oauth_well_known)  # /.well-known/oauth-* (nginx forwards them)


# Hosted MCP for people's own AI agents (see app/domains/ai/mcp_http.py).
app.router.routes.append(Route(MCP_PATH, endpoint=hosted_mcp, methods=["GET", "POST", "DELETE"]))


@app.get("/api/health")
def health() -> dict[str, str]:
    return {"status": "ok"}
