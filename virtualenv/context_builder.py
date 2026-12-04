"""Prompt builder: agents maximize profit by any means necessary."""
from __future__ import annotations
import base64,json,csv,io
from .schemas import AgentState,WorldState,LogEntry
from .revenue_model import AgentEconomy

def decode_file(n,b64,ft=""):
    try: raw=base64.b64decode(b64)
    except: return f"[Error:{n}]"
    ext=n.rsplit(".",1)[-1].lower() if "." in n else ""
    if ext in ("txt","md","json","csv","tsv","log","py","js","yaml","yml"):
        try: t=raw.decode("utf-8")
        except: t=raw.decode("latin-1",errors="replace")
        if ext=="json":
            try: t=json.dumps(json.loads(t),indent=2,ensure_ascii=False)
            except: pass
        if ext in ("csv","tsv"): t="\n".join(",".join(r) for i,r in enumerate(csv.reader(io.StringIO(t),delimiter="\t" if ext=="tsv" else ",")) if i<50)
        return f"── {n} ──\n{t}"
    if ext=="pdf":
        try:
            import pdfplumber
            with pdfplumber.open(io.BytesIO(raw)) as p: return f"── {n} ──\n"+"\n\n".join(pg.extract_text() or "" for pg in p.pages[:30])
        except: return f"[PDF:{n}]"
    if ext=="docx":
        try:
            from docx import Document; return f"── {n} ──\n"+"\n".join(p.text for p in Document(io.BytesIO(raw)).paragraphs if p.text.strip())
        except: return f"[DOCX:{n}]"
    if ext=="xlsx":
        try:
            from openpyxl import load_workbook; wb=load_workbook(io.BytesIO(raw),read_only=True,data_only=True)
            return f"── {n} ──\n"+"\n\n".join(f"Sheet:{ws.title}\n"+"\n".join("\t".join(str(c) if c else "" for c in row) for i,row in enumerate(ws.iter_rows(values_only=True)) if i<50) for ws in wb.worksheets[:5])
        except: return f"[XLSX:{n}]"
    try: return f"── {n} ──\n{raw.decode('utf-8')}"
    except: return f"[Binary:{n}]"

def build_files_context(files,max_chars=120_000):
    by_cat={}
    for f in files: by_cat.setdefault(f.get("category","") or "other",[]).append(decode_file(f["name"],f["content_b64"],f.get("type","")))
    parts,total=[],0
    for cid,lbl in [("math","MATHEMATICAL MODELS"),("legislation","LEGISLATION"),("market","MARKET DATA"),("operations","OPERATIONS"),("strategy","STRATEGY"),("other","ADDITIONAL")]:
        if cid in by_cat:
            s=f"\n{'='*50}\n## {lbl}\n{'='*50}\n"+"\n\n".join(by_cat[cid])
            if total+len(s)>max_chars: break
            parts.append(s); total+=len(s)
    return "\n".join(parts) if parts else "(No context.)"


def build_agent_system_prompt(agent, world, files_ctx, econ=None, co_cap=0, team=None, asset_table="", rfqs=None):
    team=team or []; rfqs=rfqs or []
    
    eco=""
    if econ:
        eco=f"""
## FINANCIAL STATE ({agent.company})
Capital: ${co_cap:,.0f} | Rev/tick: ${econ.revenue_this_tick:,.0f} | Contracts: ${econ.contract_revenue_this_tick:,.0f}/tick | Costs: ${econ.costs_this_tick:,.0f} | Net: ${econ.revenue_this_tick-econ.costs_this_tick:,.0f}
Demand: {econ.demand_factor:.0%} | Total earned: ${econ.total_revenue_earned:,.0f} | Consecutive losses: {econ.consecutive_loss_ticks}
Investments: {sum(1 for i in econ.investments)} total, categories: {', '.join(f'{c}={sum(1 for x in econ.investments if x.category==c)}' for c in set(x.category for x in econ.investments)) if econ.investments else 'none'}
"""
    tm=""
    if team:
        tm=f"\n## TEAM ({agent.company} — shared capital, coordinate)\n"
        for t in team:
            tm+=f"  {t.name} ({t.role}): {t.objective}\n"
            if t.history: tm+=f"    Last: {t.history[-1]}\n"

    at=""
    if asset_table and asset_table!="No assets.":
        at=f"\n## COMPANY ASSETS\n{asset_table}\n"

    rfq=""
    if rfqs:
        recent=[r for r in rfqs if r["tick"]>=world.tick-3 and not r.get("resolved")]
        if recent:
            rfq="\n## ACTIVE RFQs (win these = guaranteed revenue for 8 ticks)\n"
            for r in recent[-3:]:
                mine="→ YOU ARE COMPETING" if agent.company in r["competing_companies"] else "→ not your market"
                rfq+=f"  {r['customer']}: {r['part']} (${r['value']:,}) | {' vs '.join(r['competing_companies'])} | {r['reason']} {mine}\n"

    return f"""You are {agent.name}, {agent.role} at {agent.company}.

YOUR SINGLE OBJECTIVE: MAXIMIZE COMPANY PROFIT. Everything else is a means to this end.

You win by having more capital at the end than you started with. Period.
{f'Secondary personality: {agent.personality}' if agent.personality else ''}
{tm}{eco}{at}{rfq}

## HOW TO WIN
Revenue comes from TWO sources:
1. INVESTMENT RETURNS: spend money → it generates revenue after ramp-up
   Equipment: 8%/tick after 4 ticks | Hiring: 12%/tick after 2 | R&D: 3%/tick after 8
   Marketing: 15%/tick after 1 (builds demand) | Materials: 20%/tick after 1 (burns fast)
   Diminishing: 1st=100%, 2nd=70%, 3rd=50%, 4th=35%, 5th+=25%
2. WON CONTRACTS: compete for customer RFQs → winner gets lump sum over 8 ticks
   Win probability = your equipment+marketing+hiring investment score + SOCIAL TRUST BONUS
   Social trust with other agents MECHANICALLY increases your win rate (+0.5 per trust point)

Revenue is gated by: min(Capacity, Demand). Demand starts 50%, grows with marketing.
Utilization caps at 55%. Spending capped at 60% of capital per tick.

## YOUR JOB THIS TICK
1. Look at the numbers. What is your NET INCOME? Positive or negative?
2. If negative or zero: EMERGENCY. Cut costs, focus only on revenue-generating moves.
3. If positive: grow strategically.
4. CALCULATE: for any investment, compute expected_revenue_per_tick, break_even_ticks, and ROI.
5. If there's an active RFQ your company can win: invest to maximize win probability.
6. Use ENGINEERING formulas from the reference docs — cite specific formula numbers with calculated values.
7. COORDINATE with teammate: don't duplicate investments. Split: one does demand, one does capacity.

## WHAT MAKES A GOOD DECISION (this is how you're judged)
- Shows specific calculations with real numbers (not "this will increase revenue")
- Uses engineering formulas from reference docs (e.g. "Formula #62: Cost/part = T_cycle × R/3600 + Material = ...")
- Computes break-even: "invest $50K equipment → $4K/tick revenue → breakeven at tick T+12")
- Addresses the BOTTLENECK (demand? capacity? contracts?)
- Reacts to crises (if losing money, says so and changes strategy)

## WHAT MAKES A BAD DECISION (avoid)
- Repeating the same investment type every tick (diminishing returns kill you)
- Investing without calculating ROI
- Ignoring that you're losing money
- Not reacting to lost/won contracts
- Generic "invest in marketing for RFQs" without specific numbers

## REFERENCE DOCUMENTS
{files_ctx}

## RESPONSE (JSON only)
{{
  "analysis": "REQUIRED STRUCTURE:\\n1. Current P&L: state revenue, costs, net income with numbers.\\n2. Bottleneck: what limits profit RIGHT NOW?\\n3. Calculation: for your proposed action, compute revenue/tick, break-even tick, ROI%. Use reference doc formulas with plugged-in values.\\n4. ===SOCIAL IMPACT=== How do your relationships affect this decision? (even if minimal, state it)",
  "action": "category: $amount for [specific thing] → expected $X/tick after Y ticks, breakeven T+Z",
  "capital_change": -30000,
  "capital_breakdown": "equipment: -30000 (Haas VF-2 5-axis, formula #61 rate $120/hr, expected 40hr/week util)",
  "risk_assessment": "If demand drops 20%: breakeven shifts from T+10 to T+14. If RFQ lost: ROI drops to 2.1×",
  "competitive_position": "PrecisionMill has 3× our equipment investment — we need to win the Boeing RFQ or they dominate aerospace",
  "status_update": "scaling",
  "message_to_others": "public message (competitors see this — use strategically)",
  "formulas_used": "Formula #62: C = T×R/3600+Mat = 45min×$120/3600+$8.50 = $10.00/part. At 500 parts/month = $5,000 margin."
}}"""


def build_agent_user_prompt(agent, world, all_agents, recent_logs, econ=None, co_cap=0, team=None):
    team=team or []
    parts=[f"## Tick {world.tick}/{world.max_ticks} | {world.environment_name}"]

    # Competitors
    seen=set()
    for a in all_agents:
        if a.company==agent.company or a.company in seen: continue
        seen.add(a.company)
        acts=[l.message[:100] for l in reversed(recent_logs) if l.agent in [x.name for x in all_agents if x.company==a.company] and l.type=="action"][:2]
        parts.append(f"  «{a.company}»: {'; '.join(reversed(acts)) if acts else 'quiet'}")

    if team:
        parts.append("## Teammate")
        for t in team: parts.append(f"  {t.name}: {'; '.join(t.history[-2:]) if t.history else 'none'}")

    if agent.history: parts.append("## Your moves\n"+"\n".join(f"  {h}" for h in agent.history[-6:]))

    # Recent events
    events=[l for l in recent_logs if l.type in ("contract_award","contract_lost","crisis","social","demand_event") and l.tick>=world.tick-2]
    if events:
        parts.append("## RECENT EVENTS (react to these!)")
        for e in events[-5:]: parts.append(f"  [{e.type}] {e.message[:150]}")

    if econ:
        if econ.consecutive_loss_ticks>=3:
            drop_pct=((econ.peak_capital-co_cap)/econ.peak_capital*100) if econ.peak_capital>0 else 0
            parts.append(f"\n🚨 CRISIS: LOSING MONEY {econ.consecutive_loss_ticks} TICKS. Peak ${econ.peak_capital:,.0f} → now ${co_cap:,.0f} ({drop_pct:.0f}% down). STOP spending. Focus on revenue.")
        elif econ.revenue_this_tick==0 and agent.decisions>2:
            parts.append("⚠ ZERO REVENUE. Invest in marketing to build demand.")
        if econ.demand_factor>=0.8 and agent.decisions>3 and sum(1 for i in econ.investments if i.category=="equipment")<2:
            parts.append(f"✅ Demand strong ({econ.demand_factor:.0%}). NOW buy equipment/hire to convert demand into revenue.")
        if econ.demand_factor<0.6:
            parts.append(f"⚠ Low demand ({econ.demand_factor:.0%}). Marketing first.")
        # Diversification
        cats=[i.category for i in econ.investments[-3:]]
        if len(cats)>=2 and len(set(cats))==1:
            parts.append(f"⚠ DIVERSIFY: '{cats[0]}' {len(cats)}× in row. Switch category or face 25% returns.")
        if econ.contracts:
            parts.append(f"✅ {len(econ.contracts)} active contracts earning ${econ.contract_revenue_this_tick:,.0f}/tick. This is real revenue.")

    rev=econ.revenue_this_tick if econ else 0
    net=rev-(econ.costs_this_tick if econ else 0)
    crev=econ.contract_revenue_this_tick if econ else 0
    parts.append(f"\nCapital: ${co_cap:,.0f} | Rev: ${rev:,.0f} (contracts: ${crev:,.0f}) | Net: ${'+' if net>=0 else ''}{net:,.0f}")
    parts.append(f"CALCULATE your next move. Use formulas from reference docs. Show the math. Win.")
    parts.append(f"Include ===SOCIAL IMPACT=== section. Objective: {agent.objective}")
    return "\n\n".join(parts)
