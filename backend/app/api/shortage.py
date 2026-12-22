"""
Inventory shortage endpoints (Engine 2).

    GET  /api/shortages?demand_basis=planning
         Default analysis with NO customer commitments (the dataset has none).

    POST /api/shortages/simulate
         Same analysis with planner-entered commitments, e.g.
         {"demand_basis": "planning",
          "commitments": [{"product_id": "P101", "warehouse_id": "WH-WEST", "quantity": 150}]}

    GET  /api/shortages/demo-scenarios
         Clearly-labelled HYPOTHETICAL commitment presets for the demo.

The engine runs in well under a second, so /simulate is computed on each
request. The default analysis is cached because several pages use it.
"""

from fastapi import APIRouter, Query

from app.core import config
from app.engines.shortage.engine import run_shortage
from app.schemas.shortage import DemoScenariosResponse, ShortageRequest, ShortageResponse
from app.services.analysis_service import get_default_shortage, get_forecast
from app.services.data_service import get_bundle

router = APIRouter(prefix="/shortages", tags=["Inventory shortage"])


@router.get("", response_model=ShortageResponse)
def shortages(demand_basis: str = Query("planning", description="'planning' or 'base'")) -> dict:
    """Shortage analysis for all product x warehouse combinations, no commitments."""
    if demand_basis == "planning":
        return get_default_shortage()
    return run_shortage(get_bundle(), get_forecast(), commitments=None, demand_basis=demand_basis)


@router.post("/simulate", response_model=ShortageResponse)
def simulate(req: ShortageRequest) -> dict:
    """Shortage analysis including planner-entered customer commitments."""
    return run_shortage(
        get_bundle(), get_forecast(),
        commitments=[c.model_dump() for c in req.commitments],
        demand_basis=req.demand_basis,
    )


@router.get("/demo-scenarios", response_model=DemoScenariosResponse)
def demo_scenarios() -> dict:
    """Hypothetical commitment presets (NOT data), defined in core/config.py."""
    return {"scenarios": config.DEMO_COMMITMENT_SCENARIOS}
