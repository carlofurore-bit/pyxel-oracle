import { useState, useEffect } from "react";
import { motion, AnimatePresence } from "framer-motion";
import axios from "axios";

import { PrimaryButton } from "./components/ui";
import SetupStep from "./components/SetupStep";
import FilesStep from "./components/FilesStep";
import AgentsStep from "./components/AgentsStep";
import ParamsStep from "./components/ParamsStep";
import ReviewStep from "./components/ReviewStep";
import SimulationView from "./components/SimulationView";

import {
  INITIAL_AGENTS, INITIAL_PARAMS, STEP_LABELS,
  FILE_CATEGORIES, PRESET_DEFAULTS, PRESET_AGENTS,
  getLaunchCredits, btnStyle,
} from "./constants";

const API = import.meta.env.VITE_API_URL || "http://localhost:8000";

function usePollJob(jobId, onDone, onProgress) {
  useEffect(() => {
    if (!jobId) return;
    const interval = setInterval(async () => {
      try {
        const { data } = await axios.get(`${API}/api/job/${jobId}`);
        onProgress?.(data.progress, data.results);
        if (data.status === "completed") { clearInterval(interval); onDone?.(data.results); }
        else if (data.status === "failed") { clearInterval(interval); onDone?.(null, data.error); }
      } catch {}
    }, 2000);
    return () => clearInterval(interval);
  }, [jobId]);
}

export default function VirtualEnvTab({ onUseCredit }) {
  const [step, setStep] = useState(0);

  // Step 0
  const [envPreset, setEnvPreset] = useState(null);
  const [envName, setEnvName] = useState("");
  const [envDescription, setEnvDescription] = useState("");
  const [customField, setCustomField] = useState("");

  // Step 1 — categorized files
  const [categoryFiles, setCategoryFiles] = useState({});      // { math: [file...], legislation: [...] }
  const [categoryOverrides, setCategoryOverrides] = useState({}); // { math: "none"|"add"|"replace" }

  // Step 2
  const [agents, setAgents] = useState(INITIAL_AGENTS);

  // Auto-load preset agents when preset changes
  const handlePresetChange = (preset) => {
    setEnvPreset(preset);
    if (PRESET_AGENTS[preset]) {
      setAgents(PRESET_AGENTS[preset]);
    }
  };

  // Step 3
  const [params, setParams] = useState(INITIAL_PARAMS);

  // Step 5
  const [simRunning, setSimRunning] = useState(false);
  const [simPaused, setSimPaused] = useState(false);
  const [simTick, setSimTick] = useState(0);
  const [simLogs, setSimLogs] = useState([]);
  const [simMetrics, setSimMetrics] = useState({});
  const [simJobId, setSimJobId] = useState(null);
  const [simError, setSimError] = useState(null);

  usePollJob(simJobId,
    (results, error) => {
      if (error) { setSimError(error); setSimRunning(false); }
      else if (results) { setSimLogs(results.logs || []); setSimMetrics(results.metrics || {}); setSimRunning(false); }
    },
    (_progress, partial) => {
      if (partial?.logs) setSimLogs(partial.logs);
      if (partial?.tick) setSimTick(partial.tick);
      if (partial?.metrics) setSimMetrics(partial.metrics);
    },
  );

  const canAdvance = () => {
    if (step === 0) return envPreset && envName;
    if (step === 1) return true;
    if (step === 2) return agents.every(a => a.name && a.objective);
    if (step === 3) return params.startingCapital && params.maxTicks;
    return true;
  };

  // ── Build file payloads merging defaults + uploads ──
  const buildFilePayloads = async () => {
    const defaults = PRESET_DEFAULTS[envPreset] || {};
    const payloads = [];

    // Add default context as text "files"
    for (const cat of FILE_CATEGORIES) {
      const defText = defaults[cat.id] || "";
      const mode = categoryOverrides[cat.id] || "none";

      // Add default data unless user is replacing it
      if (defText && mode !== "replace") {
        payloads.push({
          name: `_default_${cat.id}.md`,
          content_b64: btoa(unescape(encodeURIComponent(defText))),
          type: "text/markdown",
          category: cat.id,
        });
      }

      // Add user-uploaded files for this category
      const files = categoryFiles[cat.id] || [];
      for (const f of files) {
        const b64 = await new Promise(resolve => {
          const reader = new FileReader();
          reader.onload = ev => resolve(ev.target.result.split(",")[1]);
          reader.readAsDataURL(f.file);
        });
        payloads.push({
          name: f.name,
          content_b64: b64,
          type: f.type,
          category: cat.id,
        });
      }
    }

    return payloads;
  };

  const launchSimulation = async () => {
    const credits = getLaunchCredits(agents.length);
    if (!onUseCredit("virtualenv_launch", credits)) return;

    setSimRunning(true);
    setSimError(null);
    setSimLogs([]);
    setSimTick(0);
    setSimMetrics({});
    setStep(5);

    const filePayloads = await buildFilePayloads();

    try {
      const { data } = await axios.post(`${API}/api/virtualenv/launch`, {
        environment: {
          preset: envPreset,
          name: envName,
          description: envDescription,
          custom_field: customField,
        },
        agents: agents.map(a => ({
          name: a.name, role: a.role, objective: a.objective,
          model: a.model, personality: a.personality, company: a.company || "",
          gender: a.gender || "", charisma: a.charisma || 5,
        })),
        params: {
          starting_capital: parseFloat(params.startingCapital) || 0,
          currency: params.currency,
          time_horizon: parseInt(params.timeHorizon) || 12,
          time_unit: params.timeUnit,
          tick_interval: params.tickInterval,
          max_ticks: parseInt(params.maxTicks) || 52,
          legislation_notes: params.legislationNotes,
          custom_rules: params.customRules,
        },
        files: filePayloads,
      }, { timeout: 600000 });

      if (data.job_id) setSimJobId(data.job_id);
      else if (data.logs) {
        setSimLogs(data.logs);
        setSimMetrics(data.metrics || {});
        setSimRunning(false);
      }
    } catch (e) {
      setSimError(e?.response?.data?.detail || e.message || "Launch failed");
      setSimRunning(false);
    }
  };

  return (
    <div>
      <div style={{ marginBottom: 20 }}>
        <div style={{ fontSize: 22, fontWeight: 900, color: "#e8e8f0", letterSpacing: "-0.5px" }}>
          🌐 Virtual Environment
        </div>
        <div style={{ fontSize: 13, color: "#6b7280", marginTop: 4 }}>
          Deploy autonomous AI agents into a simulated reality with your rules, your data, your objectives
        </div>
      </div>

      {step < 5 && (
        <div style={{ display: "flex", alignItems: "center", gap: 4, marginBottom: 20 }}>
          {STEP_LABELS.slice(0, 5).map((label, i) => (
            <div key={i} style={{ display: "flex", alignItems: "center", gap: 4 }}>
              <motion.button whileHover={{ scale: 1.05 }}
                onClick={() => { if (i < step) setStep(i); }}
                style={{
                  display: "flex", alignItems: "center", gap: 6,
                  background: i === step ? "rgba(108,99,255,0.15)" : i < step ? "rgba(0,200,83,0.08)" : "transparent",
                  border: `1px solid ${i === step ? "#6C63FF" : i < step ? "#00C853" : "#1e1e32"}`,
                  borderRadius: 20, padding: "5px 12px",
                  cursor: i < step ? "pointer" : "default", transition: "all 0.15s",
                }}>
                <span style={{
                  width: 18, height: 18, borderRadius: "50%",
                  display: "flex", alignItems: "center", justifyContent: "center",
                  fontSize: 10, fontWeight: 700,
                  background: i < step ? "#00C853" : i === step ? "#6C63FF" : "#1e1e32",
                  color: i <= step ? "#000" : "#6b7280",
                }}>{i < step ? "✓" : i + 1}</span>
                <span style={{
                  fontSize: 11,
                  color: i === step ? "#6C63FF" : i < step ? "#00C853" : "#6b7280",
                  fontWeight: i === step ? 700 : 400,
                }}>{label}</span>
              </motion.button>
              {i < 4 && <div style={{ width: 16, height: 1, background: "#1e1e32" }} />}
            </div>
          ))}
        </div>
      )}

      <AnimatePresence mode="wait">
        <motion.div key={step}
          initial={{ opacity: 0, y: 10 }} animate={{ opacity: 1, y: 0 }}
          exit={{ opacity: 0, y: -10 }} transition={{ duration: 0.2 }}>
          {step === 0 && (
            <SetupStep envPreset={envPreset} setEnvPreset={handlePresetChange}
              envName={envName} setEnvName={setEnvName}
              envDescription={envDescription} setEnvDescription={setEnvDescription}
              customField={customField} setCustomField={setCustomField} />
          )}
          {step === 1 && (
            <FilesStep envPreset={envPreset}
              categoryFiles={categoryFiles} setCategoryFiles={setCategoryFiles}
              categoryOverrides={categoryOverrides} setCategoryOverrides={setCategoryOverrides} />
          )}
          {step === 2 && <AgentsStep agents={agents} setAgents={setAgents} />}
          {step === 3 && <ParamsStep params={params} setParams={setParams} agentCount={agents.length} />}
          {step === 4 && (
            <ReviewStep envPreset={envPreset} envName={envName}
              params={params} agents={agents}
              uploadedFiles={Object.values(categoryFiles).flat()}
              onLaunch={launchSimulation} launching={simRunning} />
          )}
          {step === 5 && (
            <SimulationView agents={agents} params={params}
              simRunning={simRunning} simPaused={simPaused} setSimPaused={setSimPaused}
              simTick={simTick} simLogs={simLogs} simMetrics={simMetrics} simError={simError}
              onBack={() => { setStep(4); setSimRunning(false); setSimLogs([]); setSimJobId(null); }} />
          )}
        </motion.div>
      </AnimatePresence>

      {step < 5 && (
        <div style={{ display: "flex", justifyContent: "space-between", marginTop: 20 }}>
          <motion.button whileHover={{ scale: 1.02 }} whileTap={{ scale: 0.98 }}
            onClick={() => setStep(Math.max(0, step - 1))}
            disabled={step === 0}
            style={{ ...btnStyle, opacity: step === 0 ? 0.3 : 1, cursor: step === 0 ? "not-allowed" : "pointer" }}>
            ← Back
          </motion.button>
          {step < 4 && (
            <PrimaryButton onClick={() => setStep(step + 1)} disabled={!canAdvance()}>
              Continue →
            </PrimaryButton>
          )}
        </div>
      )}
    </div>
  );
}
