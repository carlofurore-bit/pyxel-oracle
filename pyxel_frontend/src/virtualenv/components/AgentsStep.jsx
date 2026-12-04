import { motion } from "framer-motion";
import { Card } from "./ui";
import {
  AGENT_MODELS, AGENT_COLORS, DEFAULT_AGENT, AGENT_NAME_POOL,
  PERSONALITY_PRESETS,
  labelStyle, inputStyle, selectStyle,
} from "../constants";

// Secondary gradient for each agent badge
const AGENT_GRADIENT_PAIRS = AGENT_COLORS.map((c, i) => [c, AGENT_COLORS[(i + 1) % AGENT_COLORS.length]]);

function AgentCard({ agent, index, agentCount, onUpdate, onRemove }) {
  const modelInfo = AGENT_MODELS.find(m => m.id === agent.model) || AGENT_MODELS[0];
  const [c1, c2] = AGENT_GRADIENT_PAIRS[index] || ["#6C63FF", "#00E5FF"];

  return (
    <Card style={{ position: "relative", padding: 16 }}>
      {agentCount > 3 && (
        <motion.button
          whileHover={{ scale: 1.15 }}
          onClick={onRemove}
          style={{
            position: "absolute", top: 10, right: 10, background: "none",
            border: "none", color: "#FF6B6B", cursor: "pointer", fontSize: 12, opacity: 0.6,
          }}
        >
          ✕
        </motion.button>
      )}

      {/* Agent identity */}
      <div style={{ display: "flex", alignItems: "center", gap: 8, marginBottom: 12 }}>
        <div style={{
          width: 28, height: 28, borderRadius: 8,
          background: `linear-gradient(135deg, ${c1}, ${c2})`,
          display: "flex", alignItems: "center", justifyContent: "center",
          fontSize: 12, fontWeight: 900, color: "#000",
        }}>
          {String.fromCharCode(65 + index)}
        </div>
        <input
          value={agent.name}
          onChange={e => onUpdate("name", e.target.value)}
          placeholder="Agent name"
          style={{ ...inputStyle, fontWeight: 700, fontSize: 14, padding: "6px 8px" }}
        />
      </div>

      <label style={{ ...labelStyle, fontSize: 10 }}>Company (agents with same company = same team)</label>
      <input
        value={agent.company || ""}
        onChange={e => onUpdate("company", e.target.value)}
        placeholder="e.g. PrecisionMill, AddiTech"
        style={{ ...inputStyle, marginBottom: 8, padding: "7px 10px", fontSize: 12, borderColor: agent.company ? "#00C853" : "#1e1e32" }}
      />

      <div style={{ display: "flex", gap: 8, marginBottom: 8 }}>
        <div style={{ flex: 1 }}>
          <label style={{ ...labelStyle, fontSize: 10 }}>Gender (social dynamics)</label>
          <select value={agent.gender || ""} onChange={e => onUpdate("gender", e.target.value)}
            style={{ ...selectStyle, width: "100%", fontSize: 11, padding: "6px 8px" }}>
            <option value="">Unspecified</option>
            <option value="M">Male</option>
            <option value="F">Female</option>
            <option value="NB">Non-binary</option>
          </select>
        </div>
        <div style={{ flex: 1 }}>
          <label style={{ ...labelStyle, fontSize: 10 }}>Charisma (1-10)</label>
          <input type="range" min="1" max="10" value={agent.charisma || 5}
            onChange={e => onUpdate("charisma", parseInt(e.target.value))}
            style={{ width: "100%", accentColor: "#F59E0B" }} />
          <div style={{ fontSize: 9, color: "#F59E0B", textAlign: "center" }}>✦ {agent.charisma || 5}/10</div>
        </div>
      </div>

      <label style={{ ...labelStyle, fontSize: 10 }}>Role / Position</label>
      <input
        value={agent.role}
        onChange={e => onUpdate("role", e.target.value)}
        placeholder="e.g. CEO, Head of R&D, Trader"
        style={{ ...inputStyle, marginBottom: 8, padding: "7px 10px", fontSize: 12 }}
      />

      <label style={{ ...labelStyle, fontSize: 10 }}>Objective</label>
      <textarea
        value={agent.objective}
        onChange={e => onUpdate("objective", e.target.value)}
        placeholder="What should this agent try to achieve?"
        style={{ ...inputStyle, height: 56, resize: "vertical", marginBottom: 8, padding: "7px 10px", fontSize: 12 }}
      />

      <label style={{ ...labelStyle, fontSize: 10 }}>Personality Preset</label>
      <div style={{ display: "flex", flexWrap: "wrap", gap: 4, marginBottom: 6 }}>
        {PERSONALITY_PRESETS.map(p => {
          const isActive = p.keyword && agent.personality.includes(p.keyword.split(" ")[0]);
          return (
            <motion.button
              key={p.id}
              whileHover={{ scale: 1.04 }}
              onClick={() => onUpdate("personality", p.keyword)}
              title={p.desc}
              style={{
                background: isActive ? "rgba(108,99,255,0.15)" : "#0a0a14",
                border: `1px solid ${isActive ? "#6C63FF" : "#1e1e32"}`,
                borderRadius: 6, padding: "3px 7px", fontSize: 10,
                color: isActive ? "#6C63FF" : "#9ca3af",
                cursor: "pointer", fontWeight: isActive ? 700 : 400,
              }}
            >
              {p.label}
            </motion.button>
          );
        })}
      </div>

      <label style={{ ...labelStyle, fontSize: 10 }}>Personality (custom)</label>
      <input
        value={agent.personality}
        onChange={e => onUpdate("personality", e.target.value)}
        placeholder="e.g. aggressive risk-taker, cautious analyst"
        style={{ ...inputStyle, marginBottom: 10, padding: "7px 10px", fontSize: 12 }}
      />

      <label style={{ ...labelStyle, fontSize: 10 }}>AI Model</label>
      <select
        value={agent.model}
        onChange={e => onUpdate("model", e.target.value)}
        style={{ ...selectStyle, width: "100%", fontSize: 12, padding: "7px 10px" }}
      >
        {AGENT_MODELS.map(m => (
          <option key={m.id} value={m.id}>
            {m.label} ({m.provider}) — {m.cost}
          </option>
        ))}
      </select>
      <div style={{ fontSize: 10, color: modelInfo.color, marginTop: 4, fontWeight: 600 }}>
        {modelInfo.provider} · {modelInfo.cost} tier
      </div>
    </Card>
  );
}

export default function AgentsStep({ agents, setAgents }) {
  const addAgent = () => {
    if (agents.length >= 7) return;
    const idx = agents.length - 3;
    const name = `Agent ${AGENT_NAME_POOL[idx] || agents.length + 1}`;
    setAgents([...agents, { ...DEFAULT_AGENT, name }]);
  };

  const removeAgent = (i) => {
    if (agents.length <= 3) return;
    setAgents(agents.filter((_, j) => j !== i));
  };

  const updateAgent = (i, field, value) => {
    setAgents(agents.map((a, j) => (j === i ? { ...a, [field]: value } : a)));
  };

  return (
    <div>
      {/* Header */}
      <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", marginBottom: 16 }}>
        <div>
          <div style={{ fontSize: 15, fontWeight: 700, color: "#e8e8f0" }}>Configure AI Agents</div>
          <div style={{ fontSize: 12, color: "#6b7280", marginTop: 2 }}>
            {agents.length}/7 agents — each will pursue its objective autonomously
          </div>
        </div>
        <motion.button
          whileHover={{ scale: 1.04 }}
          whileTap={{ scale: 0.96 }}
          onClick={addAgent}
          disabled={agents.length >= 7}
          style={{
            background: agents.length >= 7 ? "#1e1e32" : "rgba(108,99,255,0.12)",
            border: `1px solid ${agents.length >= 7 ? "#1e1e32" : "#6C63FF"}`,
            borderRadius: 10, padding: "8px 16px",
            color: agents.length >= 7 ? "#3a3a50" : "#6C63FF",
            cursor: agents.length >= 7 ? "not-allowed" : "pointer",
            fontSize: 12, fontWeight: 700,
          }}
        >
          + Add Agent
        </motion.button>
      </div>

      {/* Agent grid */}
      <div style={{
        display: "grid",
        gridTemplateColumns: agents.length > 4 ? "1fr 1fr" : "1fr 1fr 1fr",
        gap: 12,
      }}>
        {agents.map((agent, i) => (
          <AgentCard
            key={i}
            agent={agent}
            index={i}
            agentCount={agents.length}
            onUpdate={(field, value) => updateAgent(i, field, value)}
            onRemove={() => removeAgent(i)}
          />
        ))}
      </div>
    </div>
  );
}
