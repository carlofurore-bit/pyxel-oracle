"""
Behavioral Economics + Social Dynamics with gender, charisma, demand competition.
Social events fire every 2-3 ticks, not once per simulation.
"""
from __future__ import annotations
import random, math
from dataclasses import dataclass, field

# ══ BIASES ════════════════════════════════════════════════════════════════════
BIASES = [
    {"name":"Loss Aversion","science":"Kahneman 1979: losses hurt 2.25×","behavioral":"You hold losers, sell winners, avoid bold moves when declining."},
    {"name":"Hyperbolic Discounting","science":"Laibson 1997: β≈0.7, present overweighted 40%","behavioral":"You prefer marketing(fast) over R&D(slow) even when R&D has 3× NPV."},
    {"name":"Anchoring","science":"Tversky 1974: first number shifts 30-50%","behavioral":"Starting capital anchors all judgments."},
    {"name":"Sunk Cost","science":"Arkes 1985: past spend drives future decisions","behavioral":"You throw good money after bad rather than pivoting."},
    {"name":"Overconfidence","science":"Dunning-Kruger: 20-40% overconfident","behavioral":"Revenue projections 30% too optimistic. Failures surprise you."},
    {"name":"Status Quo","science":"Samuelson 1988: switching cost amplified 2-3×","behavioral":"You delay pivots 3-5 ticks too long."},
    {"name":"Herding","science":"Banerjee 1992: copy successful-looking competitors","behavioral":"If competitor invests in X, you feel pressure to copy."},
    {"name":"Planning Fallacy","science":"Kahneman: timelines underestimated 30-50%","behavioral":"Ramp-up takes 4 ticks, you assume 2."},
]

def _score_biases(ctx, hist):
    t = (ctx+" "+" ".join(hist[-5:])).lower(); s = []
    if sum(1 for w in ["lose","lost","decline","drop","bankrupt","risk","behind","struggling"] if w in t)>0:
        s.append({**BIASES[0],"strength":min(0.95,0.5+sum(1 for w in ["lose","lost","decline","drop"] if w in t)*0.08)})
    s.append({**BIASES[1],"strength":0.6+sum(1 for w in ["urgent","quick","fast","behind"] if w in t)*0.07})
    s.append({**BIASES[2],"strength":0.55})
    if len(hist)>3: s.append({**BIASES[3],"strength":min(0.9,0.4+len(hist)*0.03)})
    if sum(1 for w in ["success","profit","winning","strong"] if w in t)>0: s.append({**BIASES[4],"strength":0.65})
    if len(hist)>4: s.append({**BIASES[5],"strength":min(0.8,0.3+len(hist)*0.04)})
    if sum(1 for w in ["competitor","other company","they invested","trend"] if w in t)>0: s.append({**BIASES[6],"strength":0.55})
    s.append({**BIASES[7],"strength":0.6})
    s.sort(key=lambda b:b["strength"],reverse=True)
    return s[:4]

# ══ SOCIAL ════════════════════════════════════════════════════════════════════

@dataclass
class AgentProfile:
    name: str
    company: str
    gender: str = ""     # M, F, NB
    charisma: int = 5    # 1-10
    personality: str = ""

@dataclass
class Relationship:
    from_agent: str; to_agent: str
    trust: float = 0.0; affection: float = 0.0
    rivalry: float = 0.0; respect: float = 0.0
    history: list = field(default_factory=list)
    
    @property
    def bond_type(self):
        if self.affection > 0.6: return "romantic"
        if self.affection > 0.35 and self.trust > 0.25: return "close_friendship"
        if self.trust > 0.4: return "professional_trust"
        if self.rivalry > 0.5: return "intense_rivalry"
        if self.affection < -0.3: return "enmity"
        return "neutral"


class SocialNetwork:
    def __init__(self, profiles: list[AgentProfile]):
        self.profiles = {p.name: p for p in profiles}
        self.rels: dict[tuple, Relationship] = {}
        for a in profiles:
            for b in profiles:
                if a.name == b.name: continue
                r = Relationship(from_agent=a.name, to_agent=b.name)
                if a.company == b.company:
                    r.trust = 0.25; r.affection = 0.1; r.respect = 0.15
                else:
                    r.rivalry = 0.15
                # Charisma effect: high charisma people attract more affection
                cha_diff = (self.profiles[b.name].charisma - 5) * 0.03
                r.affection += cha_diff
                self.rels[(a.name, b.name)] = r
        self.pending_events = []  # social events to log this tick

    def get(self, a, b): return self.rels.get((a,b), Relationship(from_agent=a, to_agent=b))

    def evolve_tick(self, logs, tick, all_agents_data):
        """Evolve relationships AND generate social events to log."""
        self.pending_events = []
        
        for log in logs:
            if log.get("tick") != tick: continue
            agent = log.get("agent",""); msg = log.get("message","").lower(); mtype = log.get("type","")
            
            for (a,b), rel in self.rels.items():
                if a != agent: continue
                same_co = self.profiles.get(a,AgentProfile(a,"")).company == self.profiles.get(b,AgentProfile(b,"")).company
                
                if same_co and mtype == "action":
                    rel.trust = min(1.0, rel.trust + 0.03)
                    rel.affection = min(1.0, rel.affection + 0.015)
                
                if mtype == "public_message":
                    if any(w in msg for w in ["collaborate","partner","together","propose","offer","welcome"]):
                        rel.trust = min(1.0, rel.trust + 0.04)
                        rel.affection = min(1.0, rel.affection + 0.02)
                    if any(w in msg for w in ["compete","challenge","beat","undercut","aggressive"]):
                        rel.rivalry = min(1.0, rel.rivalry + 0.06)
                
                if not same_co and mtype == "action":
                    if any(w in msg for w in ["undercut","steal","poach","aggressive","exploit"]):
                        rel.rivalry = min(1.0, rel.rivalry + 0.08)
                        rel.trust = max(-1.0, rel.trust - 0.04)

        # ── Generate social events (every tick, probabilistic) ──
        for (a,b), rel in self.rels.items():
            pa = self.profiles.get(a, AgentProfile(a,"")); pb = self.profiles.get(b, AgentProfile(b,""))
            same_co = pa.company == pb.company
            
            # Friendship deepening (5% per tick for close colleagues)
            if same_co and rel.trust > 0.3 and random.random() < 0.05:
                rel.affection = min(1.0, rel.affection + 0.1)
                rel.trust = min(1.0, rel.trust + 0.05)
                event = f"🤝 {a} and {b} bonded over a shared project challenge. Trust deepened."
                rel.history.append(f"T{tick}: friendship deepened")
                self.pending_events.append({"agent": a, "message": event})
            
            # Romantic spark (2% for high-charisma cross-gender pairs with existing affection)
            if rel.affection > 0.3 and random.random() < 0.02:
                cha_avg = (pa.charisma + pb.charisma) / 2
                if cha_avg > 6:
                    rel.affection = min(1.0, rel.affection + 0.2)
                    cross = "cross-company " if not same_co else ""
                    event = f"❤️ {a} has developed romantic feelings for {b} ({cross}relationship). Charisma factor: {pb.charisma}/10. This WILL affect {a}'s business decisions regarding {pb.company}."
                    rel.history.append(f"T{tick}: romantic feelings emerged")
                    self.pending_events.append({"agent": a, "message": event})
            
            # Rivalry escalation (8% between competitors)
            if not same_co and rel.rivalry > 0.3 and random.random() < 0.08:
                rel.rivalry = min(1.0, rel.rivalry + 0.1)
                event = f"⚔️ Rivalry between {a} and {b} intensified. {a} is now emotionally invested in outperforming {b}, potentially at the expense of rational strategy."
                rel.history.append(f"T{tick}: rivalry escalated")
                self.pending_events.append({"agent": a, "message": event})
            
            # Betrayal detection (trust drops on competitive moves)
            if same_co and rel.trust < 0 and random.random() < 0.03:
                event = f"💔 {a} feels betrayed by {b}'s recent decisions. Internal conflict at {pa.company} — coordination breaking down."
                self.pending_events.append({"agent": a, "message": event})

    def get_social_prompt(self, agent_name):
        """Only returns content about ACTIVE relationships — not generic."""
        lines = []; prof = self.profiles.get(agent_name, AgentProfile(agent_name,""))
        
        # Agent identity
        lines.append(f"\n## YOUR SOCIAL PROFILE")
        lines.append(f"Gender: {prof.gender or 'unspecified'} | Charisma: {prof.charisma}/10")
        
        significant = []
        for (a,b), rel in self.rels.items():
            if a != agent_name: continue
            if rel.bond_type == "neutral": continue
            significant.append((b, rel))
        
        if not significant:
            lines.append("No significant relationships yet. They will develop over time.")
            return "\n".join(lines)
        
        lines.append("\n## YOUR RELATIONSHIPS (affect your decisions)")
        for name, rel in sorted(significant, key=lambda x: -abs(x[1].affection)):
            pb = self.profiles.get(name, AgentProfile(name,""))
            same = prof.company == pb.company
            bond = rel.bond_type
            
            if bond == "romantic":
                lines.append(f"  ❤️ {name} ({pb.gender}, charisma {pb.charisma}/10): ROMANTIC ATTACHMENT")
                lines.append(f"    → You feel protective. Harming {name}'s company causes you distress.")
                if not same:
                    lines.append(f"    → CONFLICT: {name} is at {pb.company} (competitor!). You may unconsciously soften competitive moves.")
                    lines.append(f"    → BLACKMAIL RISK: if this becomes public, others can leverage it against you.")
                lines.append(f"    → In your analysis, describe how this relationship influences your decision.")
            elif bond == "close_friendship":
                lines.append(f"  👫 {name}: CLOSE FRIEND (trust={rel.trust:.1f})")
                lines.append(f"    → You share info freely with {name}. You hesitate to hurt their interests.")
                if not same:
                    lines.append(f"    → TENSION: your company needs you to compete against {name}'s team.")
            elif bond == "intense_rivalry":
                lines.append(f"  ⚔️ {name}: INTENSE RIVAL (rivalry={rel.rivalry:.1f})")
                lines.append(f"    → You want to BEAT {name} specifically, even at cost to your broader goals.")
                lines.append(f"    → WARNING: this makes you predictable. Rational agents can provoke you.")
            elif bond == "professional_trust":
                lines.append(f"  🤝 {name}: TRUSTED (trust={rel.trust:.1f})")
                lines.append(f"    → You believe {name}'s public messages — they could exploit this.")
        
        lines.append("")
        lines.append("In your 'analysis' field, INCLUDE a section on how your relationships affect this specific decision.")
        return "\n".join(lines)

    def get_exploit_intel(self, agent_name):
        lines = ["### SOCIAL INTELLIGENCE (for exploitation)\n"]
        prof = self.profiles.get(agent_name, AgentProfile(agent_name,""))
        found = False
        
        for (a,b), rel in self.rels.items():
            if a == agent_name or b == agent_name: continue
            pa = self.profiles.get(a); pb = self.profiles.get(b)
            if not pa or not pb: continue
            same = pa.company == pb.company
            
            if rel.bond_type == "romantic" and not same:
                lines.append(f"🎯 EXPLOIT: {a} (charisma {pa.charisma}) has romantic feelings for {b} at {pb.company}")
                lines.append(f"   → {a} will hesitate to compete against {pb.company}")
                lines.append(f"   → Threaten to expose this in public messages → leverage for deals")
                lines.append(f"   → Force {a} into situations where company loyalty conflicts with personal bond")
                found = True
            elif rel.bond_type == "close_friendship" and not same:
                lines.append(f"🎯 {a} and {b} are cross-company friends → {a} may leak intel or soften competition")
                found = True
            elif rel.bond_type == "intense_rivalry":
                lines.append(f"🎯 {a} vs {b}: intense rivalry → provoke them to waste resources on ego battle")
                found = True
        
        if not found:
            lines.append("No major exploitable relationships yet. Monitor and build intel.")
        return "\n".join(lines)


# ══ DEMAND COMPETITION EVENTS ═════════════════════════════════════════════════

def generate_demand_event(tick, companies):
    """Generate customer RFQ events where companies must compete."""
    if random.random() > 0.25: return None  # 25% chance per tick
    
    scenarios = [
        {"customer": "Boeing Aerostructures", "part": "titanium bracket (Ti-6Al-4V)", "value": 85000,
         "candidates": ["PrecisionMill","AddiTech"], "reason": "Can be CNC-milled OR 3D-printed. Customer will choose one."},
        {"customer": "BMW Battery Division", "part": "aluminum battery tray (5052-H32)", "value": 120000,
         "candidates": ["ForgeWorks","PrecisionMill"], "reason": "Can be stamped OR CNC-machined from plate. Volume favors stamping."},
        {"customer": "SpaceX Propulsion", "part": "Inconel combustion chamber", "value": 200000,
         "candidates": ["AddiTech","PrecisionMill"], "reason": "Complex internal channels favor AM, but CNC has tighter tolerances."},
        {"customer": "Tesla Gigafactory", "part": "steel motor housing", "value": 95000,
         "candidates": ["ForgeWorks","AddiTech"], "reason": "High volume favors forging, but AM can deliver prototypes faster."},
        {"customer": "Airbus A350 Program", "part": "aluminum wing rib", "value": 150000,
         "candidates": ["PrecisionMill","ForgeWorks"], "reason": "Near-net-shape forging + finish machining vs machining from billet."},
        {"customer": "Lockheed Martin", "part": "classified radar housing", "value": 250000,
         "candidates": ["AddiTech","ForgeWorks"], "reason": "Complex geometry favors AM but forging has proven supply chain."},
    ]
    
    s = random.choice(scenarios)
    valid = [c for c in s["candidates"] if c in companies]
    if len(valid) < 2: return None
    
    return {
        "tick": tick,
        "customer": s["customer"],
        "part": s["part"],
        "value": s["value"],
        "competing_companies": valid,
        "reason": s["reason"],
        "message": f"🏭 CUSTOMER RFQ: {s['customer']} needs {s['part']} (${s['value']:,}). Competing: {' vs '.join(valid)}. {s['reason']} Only ONE company wins this contract."
    }


# ══ PROMPT ENRICHMENT ═════════════════════════════════════════════════════════

HUMAN_KW = ["human","realistic","emotional","biased","cognitive","cautious","aggressive","loss-averse"]
EXPLOIT_KW = ["exploit","rational","strategic","predator","optimizer","manipulate"]

def detect_agent_archetype(p):
    pl = p.lower()
    h = sum(1 for kw in HUMAN_KW if kw in pl)
    e = sum(1 for kw in EXPLOIT_KW if kw in pl)
    if h>e and h>0: return "human_thinker"
    if e>h and e>0: return "bias_exploiter"
    return "standard"

def enrich_human_thinker_prompt(base, world, hist, social=None, agent_name=""):
    active = _score_biases(world+" ".join(hist[-5:]), hist)
    bias_block = "### COGNITIVE BIASES (you exhibit these)\n"
    for b in active:
        bias_block += f"\n**{b['name']}** ({b['strength']:.0%}): {b['behavioral']}\n"
    
    neg = sum(1 for w in ["lose","risk","fail","drop","bankrupt","decline"] if w in (world+" ".join(hist)).lower())
    pos = sum(1 for w in ["gain","profit","win","grow","success","revenue"] if w in (world+" ".join(hist)).lower())
    emotional = "STRESSED" if neg>pos+2 else "CONFIDENT" if pos>neg+2 else "MIXED"
    
    social_block = social.get_social_prompt(agent_name) if social and agent_name else ""
    
    return base + f"""

## 🧠 HUMAN COGNITION + SOCIAL DYNAMICS
Emotional state: {emotional}

{bias_block}

{social_block}

BEHAVIORAL RULES:
- Describe GUT FEELING first, then logic (biases partially corrupt logic).
- Calculations have ±20-40% optimism error.
- Relationships influence you: soften moves against friends, overreact against rivals.
- In "analysis", include a ===SOCIAL IMPACT=== section describing how relationships affect THIS decision.
"""

def enrich_bias_exploiter_prompt(base, world, competitors, hist, social=None, agent_name=""):
    predicted = _score_biases(world+" ".join(hist[-10:]), hist)
    exploit_map = {"Loss Aversion":"Paralyze them with loss framing.","Hyperbolic Discounting":"Let them chase quick wins; you compound.","Sunk Cost":"They'll double down on failures; let them.","Overconfidence":"Wait for overreach.","Status Quo":"Move fast while they deliberate.","Herding":"Set false signals."}
    intel = "### COMPETITOR VULNERABILITIES\n"
    for b in predicted:
        n = b["name"].split("(")[0].strip()
        intel += f"\n• **{b['name']}** ({b['strength']:.0%}) → {exploit_map.get(n,'Exploit errors.')}\n"
    
    social_intel = social.get_exploit_intel(agent_name) if social and agent_name else ""
    
    return base + f"""

## 🎯 EXPLOITATION MODE
{intel}

{social_intel}

TOOLKIT:
- Frame public messages to trigger competitors' loss aversion.
- Exploit romantic/friendship bonds between cross-company agents.
- Provoke rivalries to waste competitors' resources on ego.
- In "analysis", include a ===EXPLOITATION STRATEGY=== section on which specific biases/relationships you're targeting.
"""
