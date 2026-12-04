import { motion } from "framer-motion";
import { Card } from "./ui";
import {
  CURRENCY_OPTIONS, TIME_UNIT_OPTIONS, TICK_INTERVAL_OPTIONS,
  TICK_PRESETS, DISPLAY_SPEED_OPTIONS, VIRTUALENV_CREDIT_COSTS,
  labelStyle, inputStyle, selectStyle,
} from "../constants";

export default function ParamsStep({ params, setParams, agentCount }) {
  const update = (key, value) => setParams(prev => ({ ...prev, [key]: value }));
  const tickCost = VIRTUALENV_CREDIT_COSTS.tickByAgentCount(agentCount);

  return (
    <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 20 }}>
      {/* Left: Financial + Timing */}
      <div style={{ display: "flex", flexDirection: "column", gap: 16 }}>
        <Card>
          <div style={{ fontSize: 15, fontWeight: 700, color: "#e8e8f0", marginBottom: 16 }}>
            Financial Setup
          </div>

          <label style={labelStyle}>Starting Capital</label>
          <div style={{ display: "flex", gap: 8, marginBottom: 14 }}>
            <input value={params.startingCapital} onChange={e => update("startingCapital", e.target.value)}
              placeholder="500000" type="number" style={{ ...inputStyle, flex: 1 }} />
            <select value={params.currency} onChange={e => update("currency", e.target.value)}
              style={{ ...selectStyle, width: 90 }}>
              {CURRENCY_OPTIONS.map(c => <option key={c} value={c}>{c}</option>)}
            </select>
          </div>

          <label style={labelStyle}>Time Horizon</label>
          <div style={{ display: "flex", gap: 8 }}>
            <input value={params.timeHorizon} onChange={e => update("timeHorizon", e.target.value)}
              type="number" style={{ ...inputStyle, flex: 1 }} />
            <select value={params.timeUnit} onChange={e => update("timeUnit", e.target.value)}
              style={{ ...selectStyle, width: 110 }}>
              {TIME_UNIT_OPTIONS.map(u => <option key={u} value={u}>{u}</option>)}
            </select>
          </div>
        </Card>

        {/* Simulation Length */}
        <Card>
          <div style={{ fontSize: 15, fontWeight: 700, color: "#e8e8f0", marginBottom: 4 }}>
            Simulation Length
          </div>
          <div style={{ fontSize: 11, color: "#6b7280", marginBottom: 14 }}>
            Controls how long the simulation runs. More ticks = deeper simulation.
          </div>

          <label style={labelStyle}>Tick Interval (how often agents act)</label>
          <select value={params.tickInterval} onChange={e => update("tickInterval", e.target.value)}
            style={{ ...selectStyle, width: "100%", marginBottom: 14 }}>
            {TICK_INTERVAL_OPTIONS.map(v => <option key={v} value={v}>{v}</option>)}
          </select>

          <label style={labelStyle}>Number of Ticks</label>
          <div style={{ display: "flex", flexWrap: "wrap", gap: 6, marginBottom: 10 }}>
            {TICK_PRESETS.map(p => {
              const active = params.maxTicks === p.value;
              return (
                <motion.button key={p.value} whileHover={{ scale: 1.03 }}
                  onClick={() => update("maxTicks", p.value)}
                  style={{
                    background: active ? "rgba(108,99,255,0.15)" : "#0d0d18",
                    border: `1px solid ${active ? "#6C63FF" : "#1e1e32"}`,
                    borderRadius: 8, padding: "8px 12px", cursor: "pointer",
                    textAlign: "left", transition: "all 0.15s", flex: "1 1 45%",
                  }}>
                  <div style={{ fontSize: 12, fontWeight: 700, color: active ? "#6C63FF" : "#e8e8f0" }}>
                    {p.label}
                  </div>
                  <div style={{ fontSize: 10, color: "#6b7280" }}>{p.desc}</div>
                </motion.button>
              );
            })}
          </div>

          <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
            <label style={{ ...labelStyle, marginBottom: 0, whiteSpace: "nowrap" }}>Or custom:</label>
            <input value={params.maxTicks} onChange={e => update("maxTicks", e.target.value)}
              type="number" min="1" max="500" style={{ ...inputStyle, width: 80 }} />
            <span style={{ fontSize: 11, color: "#6b7280" }}>ticks</span>
          </div>

          <div style={{
            marginTop: 10, padding: "8px 12px", background: "rgba(245,158,11,0.06)",
            border: "1px solid rgba(245,158,11,0.15)", borderRadius: 8,
            fontSize: 11, color: "#F59E0B",
          }}>
            Cost: ~{tickCost} credits/tick × {params.maxTicks} ticks ={" "}
            <strong>{tickCost * parseInt(params.maxTicks || 52)} credits</strong> max
          </div>
        </Card>
      </div>

      {/* Right: Rules + Display */}
      <div style={{ display: "flex", flexDirection: "column", gap: 16 }}>
        <Card>
          <div style={{ fontSize: 15, fontWeight: 700, color: "#e8e8f0", marginBottom: 16 }}>
            Rules & Constraints
          </div>

          <label style={labelStyle}>Legislation / Regulatory Notes</label>
          <textarea value={params.legislationNotes}
            onChange={e => update("legislationNotes", e.target.value)}
            placeholder="e.g. Agents must comply with EU GDPR, spending cap 30% per tick, fixed interest at 4.5%..."
            style={{ ...inputStyle, height: 110, resize: "vertical", marginBottom: 14 }} />

          <label style={labelStyle}>Custom Rules / World Constraints</label>
          <textarea value={params.customRules}
            onChange={e => update("customRules", e.target.value)}
            placeholder="e.g. Two agents share an office, Alpha has patent rights, market crashes 20% on tick 10..."
            style={{ ...inputStyle, height: 110, resize: "vertical" }} />

          <div style={{
            marginTop: 12, padding: "8px 12px", background: "rgba(108,99,255,0.05)",
            border: "1px solid rgba(108,99,255,0.12)", borderRadius: 8,
            fontSize: 11, color: "#9ca3af", lineHeight: 1.5,
          }}>
            These rules are injected into every agent's context. Be specific — AIs interpret literally.
          </div>
        </Card>

        <Card>
          <div style={{ fontSize: 15, fontWeight: 700, color: "#e8e8f0", marginBottom: 4 }}>
            Display Settings
          </div>
          <div style={{ fontSize: 11, color: "#6b7280", marginBottom: 12 }}>
            How fast agent actions appear in the live view.
          </div>

          <label style={labelStyle}>Speed between actions</label>
          <div style={{ display: "flex", gap: 6 }}>
            {DISPLAY_SPEED_OPTIONS.map(opt => {
              const active = params.displaySpeed === opt.value;
              return (
                <motion.button key={opt.value} whileHover={{ scale: 1.04 }}
                  onClick={() => update("displaySpeed", opt.value)}
                  style={{
                    flex: 1, background: active ? "rgba(108,99,255,0.15)" : "#0d0d18",
                    border: `1px solid ${active ? "#6C63FF" : "#1e1e32"}`,
                    borderRadius: 8, padding: "6px 4px", cursor: "pointer",
                    fontSize: 11, fontWeight: active ? 700 : 400,
                    color: active ? "#6C63FF" : "#6b7280", textAlign: "center",
                  }}>
                  {opt.label}
                </motion.button>
              );
            })}
          </div>
        </Card>
      </div>
    </div>
  );
}
