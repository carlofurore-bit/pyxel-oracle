import { motion } from "framer-motion";
import { Card } from "./ui";
import { ENV_PRESETS, labelStyle, inputStyle } from "../constants";

export default function SetupStep({
  envPreset, setEnvPreset,
  envName, setEnvName,
  envDescription, setEnvDescription,
  customField, setCustomField,
}) {
  return (
    <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 20 }}>
      <Card>
        <div style={{ fontSize: 15, fontWeight: 700, color: "#e8e8f0", marginBottom: 4 }}>
          Choose Your Field
        </div>
        <div style={{ fontSize: 12, color: "#6b7280", marginBottom: 16 }}>
          Select a domain preset or define a custom environment
        </div>
        <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 10 }}>
          {ENV_PRESETS.map(p => {
            const active = envPreset === p.id;
            return (
              <motion.button
                key={p.id}
                whileHover={{ scale: 1.02 }}
                whileTap={{ scale: 0.98 }}
                onClick={() => {
                  setEnvPreset(p.id);
                  if (p.id !== "custom") {
                    setEnvName(prev => prev || p.label);
                    setEnvDescription(prev => prev || p.desc);
                  }
                }}
                style={{
                  background: active ? "rgba(108,99,255,0.12)" : "#0d0d18",
                  border: `1px solid ${active ? "#6C63FF" : "#1e1e32"}`,
                  borderRadius: 12, padding: "14px 12px", cursor: "pointer",
                  textAlign: "left", transition: "all 0.15s",
                }}
              >
                <div style={{ fontSize: 22, marginBottom: 6 }}>{p.icon}</div>
                <div style={{ fontSize: 13, fontWeight: 700, color: active ? "#6C63FF" : "#e8e8f0" }}>
                  {p.label}
                </div>
                <div style={{ fontSize: 11, color: "#6b7280", marginTop: 2, lineHeight: 1.4 }}>
                  {p.desc}
                </div>
              </motion.button>
            );
          })}
        </div>
      </Card>

      <Card>
        <div style={{ fontSize: 15, fontWeight: 700, color: "#e8e8f0", marginBottom: 16 }}>
          Environment Details
        </div>

        <label style={labelStyle}>Environment Name</label>
        <input
          value={envName}
          onChange={e => setEnvName(e.target.value)}
          placeholder="e.g. AI Startup Battle Royale"
          style={{ ...inputStyle, marginBottom: 14 }}
        />

        {envPreset === "custom" && (
          <>
            <label style={labelStyle}>Field / Domain</label>
            <input
              value={customField}
              onChange={e => setCustomField(e.target.value)}
              placeholder="e.g. Pharmaceutical R&D, Real Estate, Agriculture"
              style={{ ...inputStyle, marginBottom: 14 }}
            />
          </>
        )}

        <label style={labelStyle}>Description</label>
        <textarea
          value={envDescription}
          onChange={e => setEnvDescription(e.target.value)}
          placeholder="Describe the scenario — what are the AIs waking up into?"
          style={{ ...inputStyle, height: 120, resize: "vertical", marginBottom: 14 }}
        />

        <div style={{
          padding: "12px 14px", background: "rgba(0,229,255,0.05)",
          border: "1px solid rgba(0,229,255,0.15)",
          borderRadius: 10, fontSize: 12, color: "#00E5FF", lineHeight: 1.5,
        }}>
          💡 The AIs will "wake up" in this reality with the context you provide — they'll
          act based on the files, rules, and objectives you configure in the next steps.
        </div>
      </Card>
    </div>
  );
}
