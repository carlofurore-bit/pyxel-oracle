export { PRESET_DEFAULTS } from "./presetData";

export const AGENT_MODELS = [
  { id: "gpt-4o-mini", label: "GPT-4o Mini", provider: "OpenAI", cost: "cheapest", color: "#10a37f" },
  { id: "gemini-3.5-flash-lite", label: "Gemini 3.5 Flash-Lite", provider: "Google", cost: "cheapest", color: "#4285f4" },
  { id: "gpt-4o", label: "GPT-4o", provider: "OpenAI", cost: "medium", color: "#10a37f" },
  { id: "gemini-2.5-pro", label: "Gemini 2.5 Pro", provider: "Google", cost: "medium", color: "#4285f4" },
];

export const ENV_PRESETS = [
  { id: "startup", label: "Tech Startup", icon: "🚀", desc: "Agents run competing startups" },
  { id: "trading", label: "Financial Trading", icon: "📈", desc: "Agents trade in simulated markets" },
  { id: "factory", label: "Manufacturing", icon: "🏭", desc: "3 companies: CNC Milling, 3D Printing, Metal Forming" },
  { id: "research", label: "Research Lab", icon: "🔬", desc: "Agents pursue scientific discoveries" },
  { id: "policy", label: "Policy Simulation", icon: "🏛", desc: "Agents navigate regulatory environments" },
  { id: "custom", label: "Custom Field", icon: "⚙", desc: "Define your own environment from scratch" },
];

export const DEFAULT_AGENT = { name:"", role:"", objective:"", model:"gpt-4o-mini", personality:"", company:"", gender:"", charisma:5 };

export const PERSONALITY_PRESETS = [
  { id: "standard", label: "Standard AI", desc: "Pure rational", keyword: "" },
  { id: "human", label: "🧠 Human Thinker", desc: "Biases, emotions (Kahneman)", keyword: "human-like emotional cognitive biased realistic" },
  { id: "exploiter", label: "🎯 Bias Exploiter", desc: "Exploits human biases", keyword: "exploit rational strategic predator optimizer" },
  { id: "cautious", label: "Cautious Human", desc: "Loss aversion, status quo", keyword: "human-like emotional cautious risk-averse loss-averse" },
  { id: "aggressive", label: "Aggressive Human", desc: "Overconfident, impulsive", keyword: "human-like emotional overconfident aggressive momentum" },
];

export const INITIAL_AGENTS = [
  { ...DEFAULT_AGENT, name:"Agent Alpha", role:"CEO", objective:"Maximize revenue", company:"Alpha Corp", personality:"human-like emotional cognitive biased realistic", gender:"M", charisma:7 },
  { ...DEFAULT_AGENT, name:"Agent Beta", role:"CTO", objective:"Ship the product", company:"Alpha Corp", gender:"F", charisma:6 },
  { ...DEFAULT_AGENT, name:"Agent Gamma", role:"CFO", objective:"Minimize burn rate", company:"Beta Inc", personality:"exploit rational strategic predator optimizer", gender:"M", charisma:8 },
];

export const PRESET_AGENTS = {
  factory: [
    { ...DEFAULT_AGENT, name:"PM-CEO", role:"CEO — PrecisionMill Inc (CNC Milling)", company:"PrecisionMill",
      objective:"Secure aerospace contracts. COO handles shop floor. DIVERSIFY investments after T2.", gender:"M", charisma:8,
      personality:"human-like emotional cognitive biased realistic" },
    { ...DEFAULT_AGENT, name:"PM-COO", role:"COO — PrecisionMill Inc (CNC Milling)", company:"PrecisionMill",
      objective:"OEE >85%, reduce per-part cost. Don't duplicate CEO's marketing. Focus: equipment, tooling, hiring.", gender:"F", charisma:6,
      personality:"" },
    { ...DEFAULT_AGENT, name:"AT-CEO", role:"CEO — AddiTech Ltd (3D Printing)", company:"AddiTech",
      objective:"Scale AM revenue. After early marketing, invest in materials+hiring. CTO handles R&D.", gender:"F", charisma:9,
      personality:"human-like emotional overconfident aggressive momentum" },
    { ...DEFAULT_AGENT, name:"AT-CTO", role:"CTO — AddiTech Ltd (3D Printing)", company:"AddiTech",
      objective:"Aerospace-grade quality, failure <2%. Focus R&D+equipment, NOT marketing.", gender:"M", charisma:5,
      personality:"human-like emotional cautious risk-averse loss-averse" },
    { ...DEFAULT_AGENT, name:"FW-CEO", role:"CEO — ForgeWorks GmbH (Metal Forming)", company:"ForgeWorks",
      objective:"Grow automotive+EV. Exploit competitors' biases. VP handles production.", gender:"M", charisma:7,
      personality:"exploit rational strategic predator optimizer" },
    { ...DEFAULT_AGENT, name:"FW-VP", role:"VP Ops — ForgeWorks GmbH (Metal Forming)", company:"ForgeWorks",
      objective:"Cut die changeover 40%, scrap <1.5%. Focus: tooling+hiring.", gender:"F", charisma:6,
      personality:"human-like emotional cognitive biased realistic" },
  ],
};

export const AGENT_NAME_POOL = ["Delta","Epsilon","Zeta","Eta"];
export const AGENT_COLORS = ["#6C63FF","#00E5FF","#FF6B6B","#F59E0B","#00C853","#E040FB","#FF7043"];
export const INITIAL_PARAMS = { startingCapital:"500000", currency:"USD", timeHorizon:"12", timeUnit:"months", tickInterval:"1 week", maxTicks:"52", legislationNotes:"", customRules:"", displaySpeed:"3" };
export const CURRENCY_OPTIONS = ["USD","EUR","GBP","JPY","BTC","Custom"];
export const TIME_UNIT_OPTIONS = ["days","weeks","months","quarters","years"];
export const TICK_INTERVAL_OPTIONS = ["1 day","3 days","1 week","2 weeks","1 month","1 quarter"];
export const TICK_PRESETS = [
  { value:"12", label:"Quick (12)", desc:"Fast test" },
  { value:"26", label:"Short (26)", desc:"~6 months" },
  { value:"52", label:"Standard (52)", desc:"~1 year" },
  { value:"104", label:"Long (104)", desc:"~2 years" },
  { value:"200", label:"Extended (200)", desc:"Deep sim" },
];
export const DISPLAY_SPEED_OPTIONS = [
  { value:"1", label:"Fast (1s)" },{ value:"2", label:"Normal (2s)" },
  { value:"3", label:"Readable (3s)" },{ value:"5", label:"Slow (5s)" },{ value:"8", label:"Very Slow (8s)" },
];
export const STEP_LABELS = ["Environment","Upload Files","AI Agents","Parameters","Review","Simulation"];
export const VIRTUALENV_CREDIT_COSTS = { launch:5, tickByAgentCount:(n) => n<=3?2:n<=5?3:4 };
export function getLaunchCredits(n) { return VIRTUALENV_CREDIT_COSTS.launch+VIRTUALENV_CREDIT_COSTS.tickByAgentCount(n); }
export function getMaxCredits(n,t) { return VIRTUALENV_CREDIT_COSTS.tickByAgentCount(n)*parseInt(t||52); }
export const FILE_CATEGORIES = [
  { id:"math", label:"📐 Mathematical Models", desc:"Equations, formulas, cost models", placeholder:"e.g. cutting force equations" },
  { id:"legislation", label:"📜 Legislation & Regulations", desc:"Legal, compliance, safety", placeholder:"e.g. OSHA, EPA" },
  { id:"market", label:"📊 Market & Financial Data", desc:"Pricing, demand, benchmarks", placeholder:"e.g. material costs" },
  { id:"operations", label:"🏗 Operations & Processes", desc:"Workflows, capacity, QC", placeholder:"e.g. cycle times" },
  { id:"strategy", label:"💡 Strategy & Domain Knowledge", desc:"Industry analysis", placeholder:"e.g. competitive dynamics" },
];
export const labelStyle = { display:"block", fontSize:11, color:"#6b7280", textTransform:"uppercase", letterSpacing:"0.08em", marginBottom:6, fontWeight:700 };
export const inputStyle = { width:"100%", background:"#0d0d18", border:"1px solid #1e1e32", borderRadius:10, padding:"10px 12px", color:"#e8e8f0", fontSize:13, fontFamily:"inherit", outline:"none", boxSizing:"border-box" };
export const selectStyle = { background:"#0d0d18", border:"1px solid #1e1e32", borderRadius:8, padding:"8px 12px", color:"#e8e8f0", fontSize:13, cursor:"pointer", outline:"none" };
export const btnStyle = { background:"#1e1e32", border:"1px solid #2a2a40", borderRadius:8, padding:"8px 14px", color:"#e8e8f0", fontSize:12, cursor:"pointer", fontWeight:600 };
