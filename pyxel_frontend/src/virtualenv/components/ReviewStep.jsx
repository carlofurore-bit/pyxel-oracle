import { Card, PrimaryButton, CreditCostPreview } from "./ui";
import {
  ENV_PRESETS, AGENT_MODELS, AGENT_COLORS,
  VIRTUALENV_CREDIT_COSTS, getLaunchCredits, getMaxCredits,
} from "../constants";

export default function ReviewStep({ envPreset, envName, params, agents, uploadedFiles, onLaunch, launching }) {
  const launchCredits = getLaunchCredits(agents.length);
  const tickCost = VIRTUALENV_CREDIT_COSTS.tickByAgentCount(agents.length);
  const maxCost = getMaxCredits(agents.length, params.maxTicks);

  return (
    <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 20 }}>
      {/* Summary */}
      <Card>
        <div style={{ fontSize: 15, fontWeight: 700, color: "#e8e8f0", marginBottom: 14 }}>
          Environment Summary
        </div>
        {[
          ["Field", ENV_PRESETS.find(p => p.id === envPreset)?.label || envPreset],
          ["Name", envName],
          ["Capital", `${Number(params.startingCapital).toLocaleString()} ${params.currency}`],
          ["Horizon", `${params.timeHorizon} ${params.timeUnit}`],
          ["Tick", params.tickInterval],
          ["Max Ticks", params.maxTicks],
          ["Files", `${uploadedFiles.length} document${uploadedFiles.length !== 1 ? "s" : ""}`],
        ].map(([k, v]) => (
          <div
            key={k}
            style={{
              display: "flex", justifyContent: "space-between", padding: "7px 0",
              borderBottom: "1px solid #1e1e32", fontSize: 12,
            }}
          >
            <span style={{ color: "#6b7280" }}>{k}</span>
            <span style={{ color: "#e8e8f0", fontWeight: 600 }}>{v}</span>
          </div>
        ))}

        <div style={{ marginTop: 16 }}>
          <CreditCostPreview
            credits={launchCredits}
            label={`Launch (5) + first tick (${tickCost})`}
          />
        </div>
        <div style={{ fontSize: 11, color: "#6b7280", marginTop: 4, lineHeight: 1.5 }}>
          Ongoing cost: ~{tickCost} credits per tick × {params.maxTicks} max ticks = up to{" "}
          <span style={{ color: "#F59E0B", fontWeight: 700 }}>{maxCost} credits</span> total.
        </div>
      </Card>

      {/* Agents overview + launch */}
      <Card>
        <div style={{ fontSize: 15, fontWeight: 700, color: "#e8e8f0", marginBottom: 14 }}>
          Agents
        </div>
        {agents.map((a, i) => {
          const modelInfo = AGENT_MODELS.find(m => m.id === a.model) || AGENT_MODELS[0];
          const c1 = AGENT_COLORS[i];
          const c2 = AGENT_COLORS[(i + 1) % AGENT_COLORS.length];
          return (
            <div
              key={i}
              style={{
                display: "flex", gap: 10, padding: "10px 12px", marginBottom: 8,
                background: "#0a0a14", borderRadius: 10, border: "1px solid #1e1e32",
              }}
            >
              <div style={{
                width: 32, height: 32, borderRadius: 8, flexShrink: 0,
                background: `linear-gradient(135deg, ${c1}, ${c2})`,
                display: "flex", alignItems: "center", justifyContent: "center",
                fontSize: 13, fontWeight: 900, color: "#000",
              }}>
                {String.fromCharCode(65 + i)}
              </div>
              <div style={{ flex: 1 }}>
                <div style={{ fontSize: 13, fontWeight: 700, color: "#e8e8f0" }}>
                  {a.name}
                  <span style={{ fontSize: 10, color: "#6b7280", fontWeight: 400, marginLeft: 6 }}>
                    {a.role}
                  </span>
                </div>
                <div style={{ fontSize: 11, color: "#9ca3af", marginTop: 2 }}>{a.objective}</div>
                <div style={{ fontSize: 10, color: modelInfo.color, marginTop: 3 }}>
                  {modelInfo.label}
                </div>
              </div>
            </div>
          );
        })}

        <PrimaryButton
          onClick={onLaunch}
          loading={launching}
          disabled={launching}
          style={{ width: "100%", justifyContent: "center", marginTop: 16 }}
        >
          🚀 Launch Simulation — {launchCredits} credits
        </PrimaryButton>
      </Card>
    </div>
  );
}
