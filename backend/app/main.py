"""
FastAPI application entry point.

HOW TO RUN
----------
    cd backend
    .venv/bin/uvicorn app.main:app --reload --port 8000

Then open http://localhost:8000/docs for interactive API documentation.

WHAT HAPPENS AT START-UP
------------------------
The ``lifespan`` function loads and cleans the Excel workbook once, before the
server accepts requests. If the workbook is missing or malformed, the server
refuses to start and prints a clear error, which is better than starting and
failing on the first click during the demo.

HOW MODULES CONNECT
-------------------
    React (Axios)  --HTTP/JSON-->  api/*.py routers
                                      |
                                      v
                          services/data_service.get_bundle()  (cached data)
                                      |
                                      v
                          engines/*  (pure Python calculations)
"""

from contextlib import asynccontextmanager
import logging

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.api import dashboard, forecast, intelligence, meta, shortage, supplier
from app.core import config
from app.core.llm_config import load_llm_settings
from app.services.analysis_service import get_forecast
from app.services.data_service import get_bundle

logging.basicConfig(level=logging.INFO, format="%(levelname)s  %(name)s: %(message)s")
log = logging.getLogger("supply_chain_api")


@asynccontextmanager
async def lifespan(_: FastAPI):
    """Load the dataset before serving requests (fail fast if it is broken)."""
    bundle = get_bundle()
    log.info(
        "Loaded %s | demand rows=%d, POs=%d, documents=%d, as-of=%s",
        bundle.source_path, len(bundle.demand), len(bundle.deliveries),
        len(bundle.documents), bundle.as_of_date.date(),
    )
    # Warm the forecasting cache so the first dashboard click is instant.
    fc = get_forecast()
    log.info("Forecasting ready | selected model=%s", fc.selected_model)
    # Log the narrator configuration WITHOUT the key (LLMSettings.__repr__ hides it).
    log.info("Q&A narrator: %s", load_llm_settings())
    yield  # The server runs while execution is paused here.


app = FastAPI(
    title="Supply Chain Demand & Shortage Intelligence API",
    description=(
        "Demand forecasting, shortage detection, supplier risk and grounded "
        "document Q&A over the HCLTech hackathon dataset."
    ),
    version="1.0.0",
    lifespan=lifespan,
)

# CORS: allow the React dev server (a different origin/port) to call this API.
app.add_middleware(
    CORSMiddleware,
    allow_origins=config.CORS_ORIGINS,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.exception_handler(ValueError)
async def value_error_handler(_: Request, exc: ValueError) -> JSONResponse:
    """
    Turn ValueErrors raised by engines (e.g. an unknown product ID) into a
    400 Bad Request with a readable message, instead of a generic 500.
    """
    return JSONResponse(status_code=400, content={"error": "bad_request", "detail": str(exc)})


# Every router is mounted under /api so the frontend can use one base URL.
app.include_router(meta.router, prefix="/api")
app.include_router(dashboard.router, prefix="/api")
app.include_router(forecast.router, prefix="/api")
app.include_router(shortage.router, prefix="/api")
app.include_router(supplier.router, prefix="/api")
app.include_router(intelligence.router, prefix="/api")
