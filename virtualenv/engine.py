"""Engine: RFQ resolution awards real revenue, social affects win rates, crisis detection."""
from __future__ import annotations
import asyncio, json, logging
from typing import Callable, Optional
from collections import defaultdict

from .schemas import AgentState, WorldState, LaunchRequest, LogEntry, SimulationResult
from .context_builder import build_files_context, build_agent_system_prompt, build_agent_user_prompt
from .agent_runner import call_agent_model
from .revenue_model import AgentEconomy, compute_tick_economics, register_investment, award_contract, resolve_rfq
from .tribe_bridge import SocialNetwork, AgentProfile, detect_agent_archetype, enrich_human_thinker_prompt, enrich_bias_exploiter_prompt, generate_demand_event

logger = logging.getLogger(__name__)

def _det_co(a):
    if a.company: return a.company
    if "—" in a.role: p=a.role.split("—")[1].strip(); return p.split("(")[0].strip() if "(" in p else p.strip()
    return a.name.split()[0] if " " in a.name else a.name

def _cs(cc): return {k:round(v,2) for k,v in cc.items()}

def _asset_table(econ, tick):
    if not econ.investments: return "No assets."
    lines = ["| # | Cat | $Invested | Tick | $/tick | Util | Dim | Status |","|-|-|-|-|-|-|-|-|"]
    for i,inv in enumerate(econ.investments):
        age=tick-inv.tick_made
        if age>inv.lifetime_ticks: st="expired"
        elif age<inv.ramp_up_ticks: st=f"ramp({inv.ramp_up_ticks-age})"
        else: st="ACTIVE"
        rev=inv.monthly_revenue*inv.utilization*(1 if st=="ACTIVE" else 0)
        lines.append(f"| {i+1} | {inv.category} | ${inv.amount:,.0f} | T{inv.tick_made} | ${rev:,.0f} | {inv.utilization:.0%} | {inv.diminishing_factor:.0%} | {st} |")
    # Contracts
    if econ.contracts:
        lines.append(""); lines.append("**Active Contracts:**")
        for c in econ.contracts:
            lines.append(f"  • {c.customer}: {c.part} — ${c.revenue_per_tick:,.0f}/tick ({c.ticks_remaining} ticks left)")
    return "\n".join(lines)


async def run_simulation(request, on_tick=None):
    env=request.environment; params=request.params
    files_ctx = build_files_context([f.model_dump() for f in request.files])

    world = WorldState(tick=0,max_ticks=params.max_ticks,environment_name=env.name,
        environment_description=env.description,preset=env.preset,currency=params.currency,
        tick_interval=params.tick_interval,time_unit=params.time_unit,
        legislation_notes=params.legislation_notes,custom_rules=params.custom_rules,
        total_capital_in_play=params.starting_capital)

    agents=[AgentState(name=a.name,role=a.role,objective=a.objective,model=a.model,
        personality=a.personality,company=a.company) for a in request.agents]
    for a in agents:
        if not a.company: a.company=_det_co(a)

    agent_extras={a.name:{"gender":getattr(a,"gender",""),"charisma":getattr(a,"charisma",5)} for a in request.agents}

    co_ag=defaultdict(list)
    for a in agents: co_ag[a.company].append(a)
    n_co=len(co_ag); cpp=params.starting_capital/max(1,n_co)
    co_cap={c:cpp for c in co_ag}
    for c,ags in co_ag.items():
        for a in ags: a.capital=cpp/len(ags)

    co_econ={c:AgentEconomy(peak_capital=cpp) for c in co_ag}

    profiles=[AgentProfile(name=a.name,company=a.company,
        gender=agent_extras.get(a.name,{}).get("gender",""),
        charisma=agent_extras.get(a.name,{}).get("charisma",5),
        personality=a.personality) for a in agents]
    social=SocialNetwork(profiles)

    logs=[]; result=SimulationResult(status="running"); active_rfqs=[]

    logs.append(LogEntry(tick=0,agent="System",type="init",
        message=f"«{env.name}» | {n_co} cos | {cpp:,.0f} {params.currency} ea | Social:ON | RFQ competition:ON (contracts award real revenue)",
        capital_snapshot=_cs(co_cap)))

    for tick in range(1,params.max_ticks+1):
        world.tick=tick

        # ═ Revenue + contracts ═
        for c,econ in co_econ.items():
            net,costs,metrics=compute_tick_economics(econ,tick)
            co_cap[c]+=net
            # Track peak
            if co_cap[c]>econ.peak_capital: econ.peak_capital=co_cap[c]

            total_rev_display = econ.revenue_this_tick
            rev_parts = [f"Rev:+{total_rev_display:,.0f}"]
            if econ.contract_revenue_this_tick > 0:
                rev_parts.append(f"Contracts:+{econ.contract_revenue_this_tick:,.0f}")
            rev_parts.append(f"Costs:-{costs:,.0f}|Net:{'+' if net>=0 else ''}{net:,.0f}|Demand:{metrics['demand_factor']:.0%}|Assets:{sum(i.amount for i in econ.investments if (tick-i.tick_made)<=i.lifetime_ticks):,.0f}")

            if net!=0 or econ.contract_revenue_this_tick>0:
                logs.append(LogEntry(tick=tick,agent=c,type="revenue",
                    message=f"📊 {' | '.join(rev_parts)}",
                    capital_snapshot=_cs(co_cap)))

            # Crisis alert
            if econ.consecutive_loss_ticks >= 3:
                logs.append(LogEntry(tick=tick,agent=c,type="crisis",
                    message=f"🚨 {c} has been LOSING MONEY for {econ.consecutive_loss_ticks} consecutive ticks! Capital: {co_cap[c]:,.0f} (was {econ.peak_capital:,.0f} at peak). URGENT: cut spending, reassess strategy.",
                    capital_snapshot=_cs(co_cap)))

        for c,ags in co_ag.items():
            for a in ags: a.capital=co_cap[c]/len(ags)

        # ═ Demand events — resolve previous, generate new ═
        # Resolve pending RFQs
        for rfq in active_rfqs:
            if rfq.get("resolved"): continue
            winner, scores = resolve_rfq(rfq, co_econ, social)
            rfq["resolved"] = True; rfq["winner"] = winner

            # Award contract to winner
            award_contract(co_econ[winner], tick, rfq["customer"], rfq["part"], rfq["value"])
            co_cap[winner] += rfq["value"] * 0.1  # 10% upfront payment

            score_str = ", ".join(f"{c}:{s:.1f}" for c,s in scores.items())
            logs.append(LogEntry(tick=tick,agent="System",type="contract_award",
                message=f"🏆 CONTRACT WON: {winner} wins {rfq['customer']} — {rfq['part']} (${rfq['value']:,}). Scores: [{score_str}]. Revenue: ${rfq['value']/8:,.0f}/tick for 8 ticks + ${rfq['value']*0.1:,.0f} upfront.",
                capital_snapshot=_cs(co_cap)))

            # Losers get notified
            for loser in rfq["competing_companies"]:
                if loser != winner:
                    logs.append(LogEntry(tick=tick,agent=loser,type="contract_lost",
                        message=f"❌ Lost {rfq['customer']} contract to {winner}. Invest more in marketing/equipment to improve win rate.",
                        capital_snapshot=_cs(co_cap)))

        # Generate new RFQ
        new_rfq = generate_demand_event(tick, list(co_ag.keys()))
        if new_rfq:
            active_rfqs.append(new_rfq)
            logs.append(LogEntry(tick=tick,agent="System",type="demand_event",
                message=new_rfq["message"],capital_snapshot=_cs(co_cap)))

        logs.append(LogEntry(tick=tick,agent="System",type="tick_start",
            message=f"━━━ Tick {tick}/{params.max_ticks} ━━━",capital_snapshot=_cs(co_cap)))

        # ═ Decisions ═
        for agent in agents:
            c=agent.company
            if co_cap[c]<=0: agent.status="bankrupt"; continue
            if agent.status in ("bankrupt","eliminated"): continue

            econ=co_econ[c]; tm=[a for a in co_ag[c] if a.name!=agent.name]
            at=_asset_table(econ,tick)

            sys_p=build_agent_system_prompt(agent,world,files_ctx,econ,co_cap[c],tm,at,
                [r for r in active_rfqs if not r.get("resolved")])
            usr_p=build_agent_user_prompt(agent,world,agents,logs[-30:],econ,co_cap[c],tm)

            arch=detect_agent_archetype(agent.personality)
            if arch=="human_thinker":
                sys_p=enrich_human_thinker_prompt(sys_p,usr_p,agent.history,social,agent.name)
            elif arch=="bias_exploiter":
                sys_p=enrich_bias_exploiter_prompt(sys_p,usr_p,
                    [{"name":a.name,"capital":a.capital,"status":a.status} for a in agents if a.company!=c],
                    [l.message for l in logs[-20:]],social,agent.name)

            dec=await call_agent_model(agent.model,sys_p,usr_p,max_tokens=1500)

            delta=dec.get("capital_change",0)
            if delta<0:
                ms=co_cap[c]*0.6
                if abs(delta)>ms: delta=-ms
                if abs(delta)>co_cap[c]: delta=-co_cap[c]
            co_cap[c]+=delta; agent.decisions+=1

            if delta<0: register_investment(econ,tick,delta,dec.get("action",""))
            if dec.get("status_update"): agent.status=dec["status_update"]
            if co_cap[c]<=0:
                co_cap[c]=0
                for a in co_ag[c]: a.status="bankrupt"

            agent.history.append(f"T{tick}: {dec.get('action','')} (co:{co_cap[c]:,.0f})")

            # Split social section
            analysis=dec.get("analysis",""); social_section=""
            for marker in ["===SOCIAL IMPACT===","===EXPLOITATION STRATEGY===","===SOCIAL"]:
                if marker in analysis:
                    idx=analysis.index(marker); social_section=analysis[idx:]; analysis=analysis[:idx].strip(); break

            parts=[]
            if analysis: parts.append(analysis)
            for key,ic in [("capital_breakdown","💰"),("risk_assessment","⚠"),("competitive_position","🎯"),("formulas_used","📐")]:
                if dec.get(key): parts.append(f"{ic} {dec[key]}")

            logs.append(LogEntry(tick=tick,agent=agent.name,type="decision",
                message="\n".join(parts) if parts else dec.get("action",""),
                capital_snapshot=_cs(co_cap)))

            if social_section:
                logs.append(LogEntry(tick=tick,agent=agent.name,type="social",
                    message=social_section.strip(),capital_snapshot=_cs(co_cap)))

            cs=f"({'+' if delta>=0 else ''}{delta:,.0f}→{co_cap[c]:,.0f})" if delta!=0 else ""
            logs.append(LogEntry(tick=tick,agent=agent.name,type="action",
                message=f"{dec.get('action','')}{cs}",capital_snapshot=_cs(co_cap)))

            if dec.get("message_to_others"):
                logs.append(LogEntry(tick=tick,agent=agent.name,type="public_message",
                    message=dec["message_to_others"],capital_snapshot=_cs(co_cap)))

        # Social evolution
        ld=[{"tick":l.tick,"agent":l.agent,"type":l.type,"message":l.message} for l in logs if l.tick==tick]
        social.evolve_tick(ld,tick,agents)
        for evt in social.pending_events:
            logs.append(LogEntry(tick=tick,agent=evt["agent"],type="social",
                message=evt["message"],capital_snapshot=_cs(co_cap)))

        world.total_capital_in_play=sum(co_cap.values())
        result.tick=tick; result.logs=list(logs)
        result.metrics=_bm(co_ag,co_cap,world,co_econ)
        if on_tick:
            try: on_tick(result)
            except: pass
        if not any(v>0 for v in co_cap.values()):
            logs.append(LogEntry(tick=tick,agent="System",type="termination",
                message="All companies bankrupt.",capital_snapshot=_cs(co_cap))); break

    result.status="completed"; result.logs=logs; result.metrics=_bm(co_ag,co_cap,world,co_econ)
    return result

def _bm(co_ag,co_cap,world,co_econ):
    m={}
    for c,ags in co_ag.items():
        econ=co_econ.get(c); cm={"capital":co_cap[c],"agents":[a.name for a in ags],
            "decisions":sum(a.decisions for a in ags),"status":"bankrupt" if co_cap[c]<=0 else "active"}
        if econ and econ.metrics_history: cm.update(econ.metrics_history[-1])
        cm["contracts_active"]=len(econ.contracts) if econ else 0
        m[c]=cm
    m["_global"]={"Tick":f"{world.tick}/{world.max_ticks}",
        "Total":f"{sum(co_cap.values()):,.0f} {world.currency}",
        "Active":sum(1 for v in co_cap.values() if v>0)}
    return m
