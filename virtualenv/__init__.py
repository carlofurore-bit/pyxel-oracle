"""Virtual Environment — multi-agent simulation with revenue model."""
from .router import router
from .engine import run_simulation
from .revenue_model import AgentEconomy, compute_tick_economics
__all__ = ["router", "run_simulation"]
