"""
Revenue model with:
  - Investments generating returns (diminishing, demand-gated)
  - RFQ contract resolution: companies COMPETE, ONE wins, gets lump-sum revenue
  - Social relationships MECHANICALLY affect win probability
  - Crisis detection for agent prompts
"""
from __future__ import annotations
import random, math
from dataclasses import dataclass, field

@dataclass
class Investment:
    tick_made: int; amount: float; category: str; description: str = ""
    monthly_revenue: float = 0.0; ramp_up_ticks: int = 3; operating_cost: float = 0.0
    lifetime_ticks: int = 52; utilization: float = 0.3; diminishing_factor: float = 1.0

PROFILES = {
    "equipment": {"rm":0.08,"ramp":4,"opc":0.02,"life":104},
    "hiring":    {"rm":0.12,"ramp":2,"opc":0.06,"life":52},
    "rnd":       {"rm":0.03,"ramp":8,"opc":0.01,"life":156},
    "marketing": {"rm":0.15,"ramp":1,"opc":0.0, "life":12},
    "materials": {"rm":0.20,"ramp":1,"opc":0.0, "life":4},
    "tooling":   {"rm":0.06,"ramp":3,"opc":0.015,"life":78},
}
DEFAULT_P = {"rm":0.05,"ramp":3,"opc":0.02,"life":52}

@dataclass
class ContractAward:
    """A resolved RFQ: one company won, gets revenue over N ticks."""
    tick_won: int; customer: str; part: str; total_value: float
    revenue_per_tick: float; ticks_remaining: int; company: str

@dataclass
class AgentEconomy:
    investments: list[Investment] = field(default_factory=list)
    contracts: list[ContractAward] = field(default_factory=list)
    total_revenue_earned: float = 0.0; total_operating_costs: float = 0.0
    revenue_this_tick: float = 0.0; costs_this_tick: float = 0.0
    contract_revenue_this_tick: float = 0.0
    demand_factor: float = 0.5; demand_built: float = 0.0
    capacity_score: float = 0.0
    metrics_history: list[dict] = field(default_factory=list)
    # Crisis tracking
    peak_capital: float = 0.0; consecutive_loss_ticks: int = 0

def classify_investment(text):
    t = text.lower()
    for cat, words in [("equipment",["machine","cnc","press","printer","mill","lathe","eos","haas","forge"]),
                       ("hiring",["hire","recruit","operator","engineer","staff","team","training"]),
                       ("rnd",["r&d","research","develop","prototype","patent","innovation"]),
                       ("marketing",["market","sales","adverti","client","customer","contract","bid","trade show"]),
                       ("materials",["material","raw","powder","aluminum","steel","titanium","stock","inventory"]),
                       ("tooling",["tool","die","fixture","jig","mold"])]:
        if any(w in t for w in words): return cat
    return "equipment"

def compute_tick_economics(econ, tick):
    # Demand from marketing
    base_d = min(1.0, 0.5 + econ.demand_built / 100_000)
    econ.demand_factor = max(0.2, min(1.2, base_d + random.uniform(-0.08, 0.08)))

    total_rev = 0.0; total_costs = 0.0; active_n = 0; total_cap = 0.0

    for inv in econ.investments:
        age = tick - inv.tick_made
        if age < inv.ramp_up_ticks or age > inv.lifetime_ticks: continue
        active_n += 1
        util = min(0.55, 0.30 + (age - inv.ramp_up_ticks) * 0.03)
        inv.utilization = util
        total_rev += inv.monthly_revenue * util * econ.demand_factor * inv.diminishing_factor
        total_costs += inv.operating_cost
        total_cap += inv.amount * util

    # Marketing boosts demand pool
    for inv in econ.investments:
        if inv.category == "marketing" and 0 <= (tick-inv.tick_made) <= inv.lifetime_ticks:
            econ.demand_built += inv.amount * 0.1

    # CONTRACT REVENUE — this is the big one
    contract_rev = 0.0
    active_contracts = []
    for c in econ.contracts:
        if c.ticks_remaining > 0:
            contract_rev += c.revenue_per_tick
            c.ticks_remaining -= 1
            active_contracts.append(c)
    econ.contracts = active_contracts
    econ.contract_revenue_this_tick = contract_rev
    total_rev += contract_rev

    econ.revenue_this_tick = total_rev; econ.costs_this_tick = total_costs
    econ.total_revenue_earned += total_rev; econ.total_operating_costs += total_costs
    econ.capacity_score = total_cap

    net = total_rev - total_costs

    # Crisis tracking
    if net < 0: econ.consecutive_loss_ticks += 1
    else: econ.consecutive_loss_ticks = 0

    m = {"revenue":round(total_rev,2),"contract_revenue":round(contract_rev,2),
         "operating_costs":round(total_costs,2),"net_income":round(net,2),
         "active_investments":active_n,"active_contracts":len(active_contracts),
         "demand_factor":round(econ.demand_factor,2),
         "utilization_avg":round(sum(i.utilization for i in econ.investments if (tick-i.tick_made)>=i.ramp_up_ticks and (tick-i.tick_made)<=i.lifetime_ticks)/max(1,active_n),2),
         "capacity_score":round(total_cap,0),"consecutive_losses":econ.consecutive_loss_ticks}
    econ.metrics_history.append({"tick":tick,**m})
    return net, total_costs, m

def register_investment(econ, tick, capital_change, action_text):
    if capital_change >= 0: return None
    amount = abs(capital_change); cat = classify_investment(action_text)
    p = PROFILES.get(cat, DEFAULT_P)
    n = sum(1 for i in econ.investments if i.category == cat)
    dim = [1.0,0.70,0.50,0.35,0.25][min(n, 4)]
    inv = Investment(tick_made=tick, amount=amount, category=cat, description=action_text[:100],
        monthly_revenue=amount*p["rm"]*dim, ramp_up_ticks=p["ramp"],
        operating_cost=amount*p["opc"], lifetime_ticks=p["life"], diminishing_factor=dim)
    econ.investments.append(inv)
    if cat == "marketing": econ.demand_built += amount * 0.5
    return inv

def award_contract(econ, tick, customer, part, value, duration_ticks=8):
    """Award a won RFQ contract — generates revenue over duration_ticks."""
    c = ContractAward(tick_won=tick, customer=customer, part=part,
        total_value=value, revenue_per_tick=value/duration_ticks,
        ticks_remaining=duration_ticks, company="")
    econ.contracts.append(c)
    return c

def resolve_rfq(rfq, company_economies, social_network=None):
    """
    Resolve an RFQ competition. Winner gets the contract.
    Win probability based on: capacity + marketing investment + social trust advantage.
    Social relationships MECHANICALLY affect win rate.
    """
    candidates = rfq["competing_companies"]
    scores = {}

    for co in candidates:
        econ = company_economies.get(co)
        if not econ: continue

        # Base score from investments
        equip = sum(i.amount for i in econ.investments if i.category == "equipment") / 100_000
        market = sum(i.amount for i in econ.investments if i.category == "marketing") / 50_000
        hire = sum(i.amount for i in econ.investments if i.category == "hiring") / 50_000
        tool = sum(i.amount for i in econ.investments if i.category == "tooling") / 50_000

        score = equip * 2 + market * 3 + hire * 1.5 + tool * 1 + random.uniform(0, 2)

        # SOCIAL BONUS: if agents at this company have trust relationships with the customer-facing agents
        if social_network:
            for (a, b), rel in social_network.rels.items():
                a_co = social_network.profiles.get(a, type('',(),{"company":""})()).company if hasattr(social_network.profiles.get(a), 'company') else ""
                b_co = social_network.profiles.get(b, type('',(),{"company":""})()).company if hasattr(social_network.profiles.get(b), 'company') else ""
                if a_co == co and b_co != co:
                    if rel.trust > 0.3: score += rel.trust * 0.5  # trust = better negotiation
                    if rel.affection > 0.4: score += 0.3  # personal connection = edge
                    if rel.rivalry > 0.5: score -= 0.2  # rivalry = customer notices tension

        scores[co] = max(0.1, score)

    # Probabilistic winner
    total = sum(scores.values())
    r = random.uniform(0, total)
    cumulative = 0
    winner = candidates[0]
    for co, s in scores.items():
        cumulative += s
        if r <= cumulative:
            winner = co; break

    return winner, scores
