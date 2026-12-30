"""HTTP surface: scrape endpoints, Prometheus service discovery, and the fault API."""

import asyncio
import logging
import secrets
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from datetime import datetime
from enum import StrEnum
from typing import Annotated, Any

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field

from . import __version__, exposition
from .config import Settings, parse_customers
from .engine import (
    ActiveScenario,
    ConflictError,
    EngineError,
    FleetEngine,
    InvalidRequestError,
    TargetNotFoundError,
)
from .scenarios import CATALOG, ScenarioName

log = logging.getLogger(__name__)
_bearer = HTTPBearer(auto_error=False)
STALE_AFTER_SECONDS = 15.0
_STATUS: dict[type[Exception], int] = {
    TargetNotFoundError: 404,
    InvalidRequestError: 422,
    ConflictError: 409,
}


class Source(StrEnum):
    DCGM = "dcgm"
    NODE = "node"
    BMC = "bmc"


class InjectRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    scenario: ScenarioName
    node: str
    gpu: int | None = Field(None, ge=0)
    intensity: float | None = Field(None, ge=0.1, le=1.0)
    duration_seconds: float | None = Field(None, gt=0, le=86_400)


class ScenarioOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    name: ScenarioName
    node: str
    gpu: int | None
    intensity: float
    remaining_seconds: float | None
    started_at: datetime


def _engine(request: Request) -> FleetEngine:
    engine: FleetEngine = request.app.state.engine
    return engine


Engine = Annotated[FleetEngine, Depends(_engine)]


async def _require_token(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> None:
    configured = request.app.state.settings.control_token
    if configured is None or not configured.get_secret_value():
        raise HTTPException(403, "Fault injection is disabled: GII_SIM_CONTROL_TOKEN is not set.")
    supplied = credentials.credentials if credentials else ""
    # compare_digest avoids leaking how many leading characters matched.
    if not secrets.compare_digest(supplied.encode(), configured.get_secret_value().encode()):
        raise HTTPException(401, "Invalid token.", headers={"WWW-Authenticate": "Bearer"})


def _text(body: str) -> Response:
    return Response(body, media_type=None, headers={"Content-Type": exposition.CONTENT_TYPE})


telemetry = APIRouter(tags=["telemetry"])
control = APIRouter(prefix="/api/v1", tags=["simulation"])
protected = [Depends(_require_token)]


@telemetry.get("/healthz")
async def healthz(request: Request) -> JSONResponse:
    age = time.monotonic() - request.app.state.last_tick
    ok = age < STALE_AFTER_SECONDS
    return JSONResponse(
        {"status": "ok" if ok else "stale", "seconds_since_tick": round(age, 1)},
        status_code=200 if ok else 503,
    )


@telemetry.get("/nodes/{node}/metrics/{source}")
async def node_metrics(node: str, source: Source, engine: Engine) -> Response:
    target = engine.get_node(node)
    match source:
        case Source.DCGM:
            return _text(exposition.render_dcgm(engine, target))
        case Source.NODE:
            return _text(exposition.render_node(target))
        case Source.BMC:
            return _text(exposition.render_bmc(target))


@telemetry.get("/metrics/inventory")
async def inventory_metrics(engine: Engine) -> Response:
    return _text(exposition.render_inventory(engine))


@telemetry.get("/metrics")
async def self_metrics(engine: Engine) -> Response:
    return _text(exposition.render_self(engine))


@telemetry.get("/sd/{source}")
async def service_discovery(source: Source, request: Request, engine: Engine) -> list[Any]:
    """Prometheus http_sd: one target per node, so each node gets its own `up` series."""
    address = request.app.state.settings.advertised_address
    return [
        {
            "targets": [address],
            "labels": {
                "__metrics_path__": f"/nodes/{name}/metrics/{source}",
                "instance": name,
                "node": name,
                # On every series, so any query or alert can be split by customer.
                "customer": node.customer,
                "telemetry_source": "simulator",
            },
        }
        for name, node in engine.nodes.items()
    ]


@control.get("/fleet")
async def fleet(engine: Engine) -> dict[str, Any]:
    return {
        "simulated": True,
        "nodes": [
            {
                "name": n.name,
                "customer": n.customer,
                "ip": n.ip,
                "subnet": n.subnet,
                "bmc_ip": n.bmc_ip,
                "gpus": len(n.gpus),
                "gpus_visible": sum(g.present for g in n.gpus),
            }
            for n in engine.nodes.values()
        ],
    }


@control.get("/scenarios/catalog")
async def catalog() -> list[dict[str, Any]]:
    return [
        {
            "name": name,
            "scope": spec.scope,
            "supports_intensity": spec.supports_intensity,
            "injected_fault": spec.injected_fault,
            "observable": spec.observable,
        }
        for name, spec in CATALOG.items()
    ]


@control.get("/scenarios", response_model=list[ScenarioOut])
async def list_scenarios(engine: Engine) -> list[ActiveScenario]:
    return list(engine.active.values())


@control.post("/scenarios", status_code=201, response_model=ScenarioOut, dependencies=protected)
async def inject(body: InjectRequest, engine: Engine) -> ActiveScenario:
    s = engine.inject(body.scenario, body.node, body.gpu, body.intensity, body.duration_seconds)
    log.info(
        "scenario_injected", extra={"id": s.id, "scenario": s.name, "node": s.node, "gpu": s.gpu}
    )
    return s


@control.delete("/scenarios/{scenario_id}", status_code=204, dependencies=protected)
async def clear(scenario_id: str, engine: Engine) -> None:
    s = engine.clear(scenario_id)
    log.info(
        "scenario_cleared", extra={"id": s.id, "scenario": s.name, "node": s.node, "gpu": s.gpu}
    )


@control.post("/nodes/{node}/gpus/{gpu}/simulated-reset", status_code=204, dependencies=protected)
async def simulated_reset(node: str, gpu: int, engine: Engine) -> None:
    """Changes simulator state only. No code path here can reach real hardware."""
    engine.simulated_gpu_reset(node, gpu)
    log.info("simulated_gpu_reset", extra={"node": node, "gpu": gpu})


async def _engine_error(_: Request, exc: Exception) -> JSONResponse:
    return JSONResponse({"detail": str(exc)}, status_code=_STATUS.get(type(exc), 400))


def create_app(settings: Settings | None = None, *, run_clock: bool = True) -> FastAPI:
    settings = settings or Settings()

    async def clock(app: FastAPI) -> None:
        while True:
            await asyncio.sleep(settings.tick_seconds)
            now = time.monotonic()
            # Use measured time so a delayed loop does not slow the simulation down, but cap
            # it: after a laptop sleep we should not replay hours of history in one go.
            app.state.engine.advance(min(now - app.state.last_tick, 30.0))
            app.state.last_tick = now

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        task = asyncio.create_task(clock(app)) if run_clock else None
        if settings.control_token is None:
            log.warning("control_token_missing", extra={"effect": "fault injection disabled"})
        log.info(
            "simulator_started",
            extra={
                "nodes": settings.node_count,
                "gpus": settings.node_count * settings.gpus_per_node,
            },
        )
        yield
        if task:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

    app = FastAPI(
        title="GII Telemetry Simulator",
        version=__version__,
        description="Synthetic telemetry only. Not connected to any real hardware.",
        lifespan=lifespan,
    )
    app.state.settings = settings
    app.state.engine = FleetEngine(
        settings.node_count,
        settings.gpus_per_node,
        settings.seed,
        parse_customers(settings.customers),
    )
    app.state.last_tick = time.monotonic()
    app.add_exception_handler(EngineError, _engine_error)
    app.include_router(telemetry)
    app.include_router(control)
    return app
