from __future__ import annotations
from typing import Optional
from pydantic import BaseModel, Field

class EnvironmentConfig(BaseModel):
    preset: str; name: str; description: str = ""; custom_field: str = ""

class AgentConfig(BaseModel):
    name: str; role: str = ""; objective: str; model: str = "gpt-4o-mini"
    personality: str = ""; company: str = ""; gender: str = ""; charisma: int = 5

class SimulationParams(BaseModel):
    starting_capital: float = 500_000; currency: str = "USD"; time_horizon: int = 12
    time_unit: str = "months"; tick_interval: str = "1 week"; max_ticks: int = 52
    legislation_notes: str = ""; custom_rules: str = ""

class FilePayload(BaseModel):
    name: str; content_b64: str; type: str = ""; category: str = ""

class LaunchRequest(BaseModel):
    environment: EnvironmentConfig
    agents: list[AgentConfig] = Field(..., min_length=3, max_length=7)
    params: SimulationParams; files: list[FilePayload] = []

class AgentState(BaseModel):
    name: str; role: str; objective: str; model: str; personality: str
    company: str = ""; capital: float = 0.0; decisions: int = 0; status: str = "active"
    history: list[str] = Field(default_factory=list); inventory: dict = Field(default_factory=dict)

class WorldState(BaseModel):
    tick: int = 0; max_ticks: int = 52; environment_name: str = ""
    environment_description: str = ""; preset: str = ""; currency: str = "USD"
    tick_interval: str = "1 week"; time_unit: str = "months"
    legislation_notes: str = ""; custom_rules: str = ""
    global_events: list[str] = Field(default_factory=list)
    market_conditions: str = "stable"; total_capital_in_play: float = 0.0

class LogEntry(BaseModel):
    tick: int; agent: str = "System"; type: str = ""; message: str = ""
    capital_snapshot: dict = Field(default_factory=dict)

class SimulationResult(BaseModel):
    logs: list[LogEntry] = []; metrics: dict = Field(default_factory=dict)
    tick: int = 0; status: str = "running"; error: Optional[str] = None
