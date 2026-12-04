import { useState, useEffect, useRef, useCallback } from "react";
import { motion, AnimatePresence } from "framer-motion";
import axios from "axios";
import { VirtualEnvTab } from "./virtualenv";

// Tone.js browser preview
let _tone = null;
async function getTone() {
  if (_tone) return _tone;
  return new Promise((resolve, reject) => {
    const s = document.createElement('script');
    s.src = 'https://cdnjs.cloudflare.com/ajax/libs/tone/14.8.49/Tone.js';
    s.onload = () => { _tone = window.Tone; resolve(window.Tone); };
    s.onerror = reject;
    document.head.appendChild(s);
  });
}

const API = import.meta.env.VITE_API_URL || "http://localhost:8000";

// ── Design tokens ─────────────────────────────────────────────────────────────
// ── Unified Credit System ─────────────────────────────────────────────────────
// All actions cost credits. Credits never expire or renew.
// Free tier is lifetime — not monthly.
const CREDIT_COSTS = {
  // Diagrams — v3 single-image root-style
  "Figure (Standard)":           { credits: 8,   detail: "Full-canvas diagram · gpt-image-1 medium" },
  "Figure (Premium)":            { credits: 16,  detail: "Full-canvas diagram · gpt-image-1 high" },
  "Figure (Ultra)":              { credits: 28,  detail: "2 candidates, best selected · gpt-image-1 high" },
  // Music
  "Music (MIDI only)":           { credits: 1,   detail: "Local synthesis, MIDI export" },
  "Music (Suno AI)":             { credits: 5,   detail: "AI audio, professional quality" },
  "Music (Suno V5 + stems)":     { credits: 12,  detail: "Highest quality + stems" },
  // Video
  "Video 6s (Budget — Hailuo 768p)":   { credits: 27,  detail: "768p, KIE, $0.27" },
  "Video 10s (Standard — Kling 3.0)":  { credits: 100, detail: "1080p, multi-shot + audio, $1.00" },
  "Video 8s (Premium — Veo Fast)":     { credits: 80,  detail: "720p, best photorealism, $0.80" },
  "Video 10s (Budget — Hailuo 768p)":  { credits: 45,  detail: "Hailuo 768p 10s" },
  "Video 15s (Standard — Kling 3.0)":  { credits: 150, detail: "Kling 3.0 pro 15s" },
  "Video 8s (Ultra — Veo Quality)":    { credits: 400, detail: "Veo 3.1 1080p cinematic" },
  // Image
  "Image (720p fast)":           { credits: 4,   detail: "DALL-E 3 standard" },
  "Image (1080p)":               { credits: 8,   detail: "DALL-E 3 HD" },
  "Image (4K refined)":          { credits: 25,  detail: "DALL-E 3 HD + refinement" },
  // Image refinement
  "Refinement 2K":               { credits: 15,  detail: "1920×1080" },
  "Refinement 4K":               { credits: 25,  detail: "3840×2160" },
  // Movie
  "Movie scene (Budget)":        { credits: 33,  detail: "Hailuo 768p + Suno music" },
  "Movie scene (Standard)":      { credits: 106, detail: "Kling 3.0 multi-shot + Suno music" },
  "Movie scene (Premium)":       { credits: 422, detail: "Veo 3.1 Quality + Suno stems" },
  // Voice Mirror
  "Mirror — Budget upload":     { credits: 1,   detail: "Text file, flat rate" },
  "Mirror — Standard (per min)":{ credits: 1,   detail: "Per sampled minute (~25% of audio)" },
  "Mirror — Premium (per min)": { credits: 1,   detail: "Per minute full transcription" },
  "Mirror — Keyframes":         { credits: 1,   detail: "Per 5 video keyframes analyzed" },
  "Mirror — Paste Text":        { credits: 1,   detail: "Flat rate, any length" },
  "Mirror — Analyze Profile":   { credits: 8,   detail: "GPT-4o radar + persona (2 passes)" },
  "Mirror — Chat Reply":        { credits: 1,   detail: "Persona answers as you" },
  "Mirror — Chat (Restricted)":  { credits: 2,   detail: "Restricted memory + validation pass" },
  "Mirror — Fish Humanized":     { credits: 2,   detail: "Cloned voice + emotion processing" },
};

const PLANS = {
  free: {
    label: "Explorer", price: "$0", color: "#6C63FF",
    credits_total: 50,       // lifetime, never renews
    monthly: false,
    tagline: "50 credits — forever. No renewals.",
    perks: [
      "50 lifetime credits (never expire, never renew)",
      "= 5 image-mode diagrams, or 12 SVG diagrams",
      "= 3 image refinements (2K)",
      "No video generation",
      "PNG + SVG export",
    ],
  },
  starter: {
    label: "Starter", price: "$4.99", color: "#6C63FF",
    credits_total: 300,
    monthly: true,
    tagline: "300 credits/month — cheapest than root",
    perks: [
      "300 credits/month (reset monthly)",
      "= 30 image diagrams or 75 SVG diagrams",
      "= 20 image refinements (2K)",
      "= 3 standard 10s Kling videos",
      "PNG + SVG export",
      "Email support",
    ],
  },
  creator: {
    label: "Creator", price: "$19.99", color: "#00E5FF",
    credits_total: 1500,
    monthly: true,
    tagline: "1,500 credits/month — video included",
    perks: [
      "1,500 credits/month",
      "= 150 image diagrams or 375 SVG diagrams",
      "= 100 image refinements (2K) or 60 (4K)",
      "= 15 standard Kling videos or 18 Veo Fast",
      "Book to Movie (up to 12 scenes/mo)",
      "PNG + SVG export, 4K refinement",
      "Priority support",
    ],
  },
  studio: {
    label: "Studio", price: "$59.99", color: "#FF6B6B",
    credits_total: 6000,
    monthly: true,
    tagline: "6,000 credits/month — unlimited practical use",
    perks: [
      "6,000 credits/month",
      "= 600 image diagrams or 1,500 SVG diagrams",
      "= 400 image refinements (2K)",
      "= 60 standard Kling videos or 15 Veo Quality",
      "Full Book to Movie (entire novels)",
      "API access",
      "PNG + SVG + PDF export",
      "Dedicated support",
    ],
  },
};

// ── Hooks ─────────────────────────────────────────────────────────────────────
function usePollJob(jobId, onDone, onProgress) {
  useEffect(() => {
    if (!jobId) return;
    const interval = setInterval(async () => {
      try {
        const { data } = await axios.get(`${API}/api/job/${jobId}`);
        onProgress?.(data.progress, data.results, data);
        if (data.status === "completed") {
          clearInterval(interval);
          onDone?.(data.results, undefined, data);
        } else if (data.status === "failed") {
          clearInterval(interval);
          onDone?.(data.results, data.error, data);
        }
      } catch {}
    }, 2000);
    return () => clearInterval(interval);
  }, [jobId]);
}

// ── Components ────────────────────────────────────────────────────────────────
function GlowOrb({ x, y, color, size = 400 }) {
  return (
    <div style={{
      position: "fixed", left: x, top: y, width: size, height: size,
      borderRadius: "50%", background: color, opacity: 0.04,
      filter: "blur(80px)", pointerEvents: "none", zIndex: 0,
      transform: "translate(-50%, -50%)",
    }} />
  );
}

function CreditBar({ used, total, color, label }) {
  const pct = total >= 99999 ? 100 : Math.max(0, ((total - used) / total) * 100);
  const remaining = total >= 99999 ? "∞" : Math.max(0, total - used);
  return (
    <div style={{ marginBottom: 10 }}>
      <div style={{ display: "flex", justifyContent: "space-between", marginBottom: 4 }}>
        <span style={{ fontSize: 11, color: "#6b7280", textTransform: "uppercase", letterSpacing: "0.08em" }}>{label}</span>
        <span style={{ fontSize: 11, color, fontWeight: 700 }}>{remaining}{total < 99999 ? `/${total}` : ""}</span>
      </div>
      <div style={{ height: 3, background: "#1e1e32", borderRadius: 2, overflow: "hidden" }}>
        <motion.div
          initial={{ width: 0 }}
          animate={{ width: `${pct}%` }}
          transition={{ duration: 0.8, ease: "easeOut" }}
          style={{ height: "100%", background: color, borderRadius: 2 }}
        />
      </div>
    </div>
  );
}

function Spinner({ size = 20 }) {
  return (
    <motion.div
      animate={{ rotate: 360 }}
      transition={{ duration: 1, repeat: Infinity, ease: "linear" }}
      style={{
        width: size, height: size, borderRadius: "50%",
        border: `2px solid rgba(108,99,255,0.2)`,
        borderTopColor: "#6C63FF",
        display: "inline-block",
      }}
    />
  );
}

function PrimaryButton({ children, onClick, loading, disabled, style = {} }) {
  return (
    <motion.button
      whileHover={{ scale: 1.02, opacity: 0.95 }}
      whileTap={{ scale: 0.98 }}
      onClick={onClick}
      disabled={disabled || loading}
      style={{
        background: "linear-gradient(135deg, #6C63FF, #00E5FF)",
        border: "none", borderRadius: 12, padding: "12px 24px",
        color: "#000", fontWeight: 700, fontSize: 14, cursor: "pointer",
        display: "flex", alignItems: "center", gap: 8,
        opacity: disabled || loading ? 0.5 : 1,
        letterSpacing: "0.03em", ...style,
      }}
    >
      {loading && <Spinner size={16} />}
      {children}
    </motion.button>
  );
}

function Card({ children, style = {} }) {
  return (
    <motion.div
      initial={{ opacity: 0, y: 12 }}
      animate={{ opacity: 1, y: 0 }}
      style={{
        background: "#13131f", border: "1px solid #1e1e32",
        borderRadius: 16, padding: 20, ...style,
      }}
    >
      {children}
    </motion.div>
  );
}

function CreditCostPreview({ credits, label }) {
  if (!credits || credits <= 0) return null;
  const dollars = (credits * 0.01).toFixed(2);
  return (
    <div style={{
      display: "flex", alignItems: "center", gap: 8, padding: "8px 14px",
      background: "rgba(108,99,255,0.06)", border: "1px solid rgba(108,99,255,0.2)",
      borderRadius: 10, marginBottom: 12, fontSize: 12,
    }}>
      <span style={{ color: "#6C63FF", fontWeight: 700 }}>⚡ {credits} credits</span>
      <span style={{ color: "#6b7280" }}>(${dollars})</span>
      {label && <span style={{ color: "#9ca3af", marginLeft: "auto", fontSize: 11 }}>{label}</span>}
    </div>
  );
}

function QualityTierSelector({ tiers, selected, onSelect, compact = false }) {
  if (!tiers || tiers.length === 0) return null;
  return (
    <div style={{ marginBottom: compact ? 8 : 16 }}>
      {!compact && (
        <label style={{ display: "block", fontSize: 11, color: "#6b7280",
          textTransform: "uppercase", letterSpacing: "0.08em", marginBottom: 6, fontWeight: 700 }}>
          Quality Tier
        </label>
      )}
      <div style={{ display: "flex", gap: 8 }}>
        {tiers.map(t => {
          const active = selected === t.quality;
          const color = t.quality === "economic" ? "#00C853" :
                       t.quality === "standard" ? "#6C63FF" : "#FF6B6B";
          return (
            <motion.button key={t.quality} whileHover={{ scale: 1.02 }}
              onClick={() => onSelect(t.quality)}
              style={{
                flex: 1, background: active ? `${color}15` : "#0d0d18",
                border: `1px solid ${active ? color : "#1e1e32"}`,
                borderRadius: 10, padding: compact ? "8px 10px" : "10px 12px",
                cursor: "pointer", textAlign: "left", transition: "all 0.15s",
              }}>
              <div style={{ fontSize: 12, fontWeight: 700, color: active ? color : "#e8e8f0",
                marginBottom: 2 }}>
                {t.label}
                {t.default && !active && (
                  <span style={{ fontSize: 9, color: "#6b7280", marginLeft: 4,
                    textTransform: "uppercase" }}>default</span>
                )}
              </div>
              <div style={{ fontSize: 10, color: "#6b7280" }}>
                {t.credits} cr · ${t.dollars.toFixed(2)}
              </div>
              {!compact && t.quality_note && (
                <div style={{ fontSize: 10, color: "#4a4a6a", marginTop: 2, lineHeight: 1.3 }}>
                  {t.quality_note}
                </div>
              )}
            </motion.button>
          );
        })}
      </div>
    </div>
  );
}

// Quality tier configs (matching quality_tiers.py)
const MUSIC_TIERS = [
  { quality: "economic", label: "MIDI only", credits: 1, dollars: 0.01, quality_note: "Synth sound. Good for MIDI editing.", default: false },
  { quality: "standard", label: "Suno AI", credits: 5, dollars: 0.05, quality_note: "Professional quality audio.", default: true },
  { quality: "premium", label: "Suno V5 + stems", credits: 12, dollars: 0.12, quality_note: "Highest quality + stems.", default: false },
];

const VIDEO_TIERS_SHORT = [
  { quality: "budget", label: "Hailuo 6s 768p", credits: 27, dollars: 0.27, quality_note: "Good physics, great for testing.", default: false },
  { quality: "standard", label: "Kling 3.0 10s", credits: 100, dollars: 1.00, quality_note: "Multi-shot, native audio. Best value.", default: true },
  { quality: "premium", label: "Veo 3.1 Fast 8s", credits: 80, dollars: 0.80, quality_note: "Best photorealism + lip-sync.", default: false },
  { quality: "ultra", label: "Veo 3.1 Quality 8s", credits: 400, dollars: 4.00, quality_note: "Cinematic. For final renders.", default: false },
];

const VIDEO_TIERS_LONG = [
  { quality: "budget", label: "Hailuo 10s 768p", credits: 45, dollars: 0.45, quality_note: "Budget, longer clip.", default: false },
  { quality: "standard", label: "Kling 3.0 15s", credits: 150, dollars: 1.50, quality_note: "Multi-shot, max duration.", default: true },
  { quality: "premium", label: "Veo 3.1 Fast 8s", credits: 80, dollars: 0.80, quality_note: "Best photorealism + lip-sync.", default: false },
  { quality: "ultra", label: "Veo 3.1 Quality 8s", credits: 400, dollars: 4.00, quality_note: "Cinematic. For final renders.", default: false },
];

const MOVIE_SCENE_TIERS = [
  { quality: "economic", label: "Budget scene", credits: 33, dollars: 0.33, quality_note: "Hailuo 768p + Suno music.", default: false },
  { quality: "standard", label: "Standard scene", credits: 106, dollars: 1.06, quality_note: "Kling 3.0 multi-shot + Suno.", default: true },
  { quality: "premium", label: "Premium scene", credits: 422, dollars: 4.22, quality_note: "Veo 3.1 Quality + Suno stems.", default: false },
];



const MANGA_TIERS = [
  {
    quality: "budget",
    label:   "Preview",
    credits: 32,
    dollars: 0.32,
    quality_note: "gpt-image-2 low + cached planning · cheap intent-preserving draft",
    default: false,
  },
  {
    quality: "standard",
    label:   "Standard",
    credits: 245,
    dollars: 2.45,
    quality_note: "gpt-image-1.5 medium + GPT-5.4 planning · cheaper reference consistency test",
    default: true,
  },
  {
    quality: "premium",
    label:   "Premium",
    credits: 760,
    dollars: 7.60,
    quality_note: "gpt-image-2 high + GPT-5.4 planning · maximum quality",
    default: false,
  },
];

const IMAGE_TIERS = [
  { quality: "low",    label: "720p fast",   credits: 4,  dollars: 0.04, quality_note: "gpt-image-1. Quick iterations." },
  { quality: "medium", label: "1080p",        credits: 8,  dollars: 0.08, quality_note: "Flux Dev. Fast open-weight model.", default: true },
  { quality: "high",   label: "4K refined",   credits: 25, dollars: 0.25, quality_note: "Flux 1.1 Pro Ultra. Native 2K, best quality." },
];

function getVideoTiers(duration) {
  if (duration <= 10) return VIDEO_TIERS_SHORT;
  return VIDEO_TIERS_LONG;
}

function getVideoCreditCost(duration, quality) {
  const tiers = getVideoTiers(duration);
  const tier = tiers.find(t => t.quality === quality) || tiers.find(t => t.default);
  return tier ? tier.credits : 100;
}

function FidelityBadge({ score, failures }) {
  if (score == null) return null;
  const color = score >= 8 ? "#00E5FF" : score >= 6 ? "#F59E0B" : "#FF6B6B";
  const label = score >= 8 ? "High" : score >= 6 ? "Medium" : "Low";
  return (
    <div style={{ display: "flex", alignItems: "center", gap: 8, marginTop: 8 }}>
      <span style={{ fontSize: 11, color: "#6b7280", textTransform: "uppercase", letterSpacing: "0.08em" }}>Fidelity</span>
      <span style={{
        background: `rgba(${color === "#00E5FF" ? "0,229,255" : color === "#F59E0B" ? "245,158,11" : "255,107,107"},0.1)`,
        border: `1px solid ${color}`, borderRadius: 6,
        padding: "2px 8px", fontSize: 12, fontWeight: 700, color,
      }}>
        {score}/10 {label}
      </span>
      {failures?.length > 0 && (
        <span style={{ fontSize: 11, color: "#FF6B6B" }}>⚠ {failures.length} issue{failures.length > 1 ? "s" : ""}</span>
      )}
    </div>
  );
}

function CandidateCard({ candidate, index }) {
  const [showChecklist, setShowChecklist] = useState(false);
  const img = candidate.images?.final || candidate.images?.planner;
  const svg = candidate.svg?.final;

  const downloadFile = (data, filename, mime) => {
    const a = document.createElement("a");
    a.href = `data:${mime};base64,${btoa(data)}`;
    if (mime === "image/svg+xml") a.href = `data:${mime};charset=utf-8,${encodeURIComponent(data)}`;
    a.download = filename;
    a.click();
  };

  return (
    <Card style={{ position: "relative", overflow: "hidden" }}>
      <div style={{
        position: "absolute", top: 12, left: 12, zIndex: 2,
        background: "rgba(108,99,255,0.15)", border: "1px solid rgba(108,99,255,0.3)",
        borderRadius: 6, padding: "2px 8px", fontSize: 11, color: "#6C63FF", fontWeight: 700,
      }}>
        #{index + 1}
      </div>

      {img ? (
        <img
          src={`data:image/jpeg;base64,${img}`}
          alt={`Candidate ${index + 1}`}
          style={{ width: "100%", borderRadius: 8, display: "block", marginBottom: 12 }}
        />
      ) : (
        <div style={{
          height: 200, background: "#0d0d18", borderRadius: 8,
          display: "flex", alignItems: "center", justifyContent: "center",
          color: "#6b7280", fontSize: 13, marginBottom: 12,
        }}>
          Generating...
        </div>
      )}

      <FidelityBadge score={candidate.verifier_score} failures={candidate.verifier_failures} />

      <div style={{ display: "flex", gap: 8, marginTop: 12 }}>
        {img && (
          <motion.button
            whileHover={{ scale: 1.02 }}
            onClick={() => {
              const a = document.createElement("a");
              a.href = `data:image/jpeg;base64,${img}`;
              a.download = `pyxeloracle_candidate_${index + 1}.jpg`;
              a.click();
            }}
            style={{
              flex: 1, background: "#1e1e32", border: "1px solid #2a2a40",
              borderRadius: 8, padding: "8px 12px", color: "#e8e8f0",
              fontSize: 12, cursor: "pointer", fontWeight: 600,
            }}
          >
            ⬇ PNG
          </motion.button>
        )}
        {svg && (
          <motion.button
            whileHover={{ scale: 1.02, borderColor: "#6C63FF" }}
            onClick={() => {
              const blob = new Blob([svg], { type: "image/svg+xml" });
              const url = URL.createObjectURL(blob);
              const a = document.createElement("a");
              a.href = url;
              a.download = `pyxeloracle_candidate_${index + 1}.svg`;
              a.click();
            }}
            style={{
              flex: 1, background: "rgba(108,99,255,0.08)",
              border: "1px solid rgba(108,99,255,0.3)",
              borderRadius: 8, padding: "8px 12px", color: "#6C63FF",
              fontSize: 12, cursor: "pointer", fontWeight: 600,
            }}
          >
            ⬇ SVG
          </motion.button>
        )}
      </div>

      {candidate.verifier_checklist?.length > 0 && (
        <div style={{ marginTop: 10 }}>
          <button
            onClick={() => setShowChecklist(v => !v)}
            style={{ background: "none", border: "none", color: "#6b7280",
              fontSize: 11, cursor: "pointer", padding: 0 }}
          >
            {showChecklist ? "▲" : "▼"} Fidelity checklist
          </button>
          <AnimatePresence>
            {showChecklist && (
              <motion.div
                initial={{ height: 0, opacity: 0 }}
                animate={{ height: "auto", opacity: 1 }}
                exit={{ height: 0, opacity: 0 }}
                style={{ overflow: "hidden", marginTop: 8 }}
              >
                {candidate.verifier_checklist.map((item, i) => (
                  <div key={i} style={{ fontSize: 11, color: "#9ca3af", marginBottom: 4 }}>
                    {item.status === "PASS" ? "✅" : "❌"} <strong>{item.item}</strong>: {item.detail}
                  </div>
                ))}
              </motion.div>
            )}
          </AnimatePresence>
        </div>
      )}
    </Card>
  );
}


// ── ImageTab ──────────────────────────────────────────────────────────────────
const IMAGE_MODES = [
  {
    id: "contextualized",
    icon: "🌍",
    label: "Contextualized",
    desc: "Full realistic scene — environment, lighting, secondary elements",
    color: "#6C63FF",
    thinkingLabel: "Building scene context",
    placeholders: [
      "Identifying subjects and surface details…",
      "Setting scene, environment, time of day…",
      "Adding secondary elements and depth…",
      "Calibrating lighting and atmosphere…",
      "Finalising composition and camera framing…",
    ],
    promptHint: "Describe the scene briefly — the AI will fill in everything else.\n\nExamples:\n• Scuba diver and dolphin in the open sea\n• Formula 1 pit stop at night\n• Zeolite fridge drawer with ethylene flow arrows",
  },
  {
    id: "anime",
    icon: "🎌",
    label: "Anime Style",
    desc: "Ghibli / anime art direction — richly painted and expressive",
    color: "#FF6B6B",
    thinkingLabel: "Directing anime scene",
    placeholders: [
      "Designing characters and costumes…",
      "Painting the anime background…",
      "Setting emotional register and mood…",
      "Applying cel-shading and lighting…",
    ],
    promptHint: "Describe the scene or characters.\n\nExamples:\n• A samurai at the edge of a cliff at sunset\n• A girl reading in a magical forest library\n• Two robots sharing an umbrella in the rain",
  },
  {
    id: "logo",
    icon: "◈",
    label: "Logo",
    desc: "Minimal, impactful brand mark — flat design on white",
    color: "#00E5FF",
    thinkingLabel: "Designing logo concept",
    placeholders: [
      "Distilling the core concept…",
      "Choosing the single key symbol…",
      "Refining geometry and color palette…",
    ],
    promptHint: "Describe the brand concept.\n\nExamples:\n• Neural network connecting nodes (AI startup)\n• Mountain peak with rising sun (outdoor brand)\n• Leaf inside a water drop (eco cosmetics)",
  },
  {
    id: "pure",
    icon: "○",
    label: "Pure Image",
    desc: "Exact prompt only — isolated on white, no additions",
    color: "#9ca3af",
    thinkingLabel: null,
    placeholders: [],
    promptHint: "Describe exactly what to render. Nothing will be added.\n\nExamples:\n• A single red apple\n• Exploded view of a MEMS pressure sensor\n• ATP synthase molecular structure",
  },
];

function ImageTab({ onUseCredit }) {
  const [prompt, setPrompt]                 = useState("");
  const [mode, setMode]                     = useState("contextualized");
  const [quality, setQuality]               = useState("medium");
  const [loading, setLoading]               = useState(false);
  const [imageB64, setImageB64]             = useState(null);
  const [error, setError]                   = useState(null);
  const [contextChain, setContextChain]     = useState([]);
  const [enhancedPrompt, setEnhancedPrompt] = useState("");
  const [showContext, setShowContext]        = useState(true);
  const [thinkingTick, setThinkingTick]     = useState(0);

  const modeConf = IMAGE_MODES.find(m => m.id === mode) || IMAGE_MODES[0];
  const COSTS    = { low: 4, medium: 8, high: 25 };

  const PRESETS = [
    { label: "Scientific diagram", suffix: ", publication-quality scientific diagram, clean labels" },
    { label: "Nature figure",      suffix: ", Nature journal style, muted colors, cross-section view" },
    { label: "Patent drawing",     suffix: ", patent-style technical drawing, black lines, hatching" },
    { label: "Infographic",        suffix: ", modern infographic, bold colors, clean typography" },
  ];

  // Advance animated thinking ticker
  useEffect(() => {
    if (!loading || !modeConf.thinkingLabel) { setThinkingTick(0); return; }
    setThinkingTick(0);
    const id = setInterval(() => setThinkingTick(t => t + 1), 1900);
    return () => clearInterval(id);
  }, [loading, mode]);

  const generate = async () => {
    if (!prompt.trim()) return;
    if (!onUseCredit("image", COSTS[quality])) return;
    setLoading(true);
    setImageB64(null);
    setError(null);
    setContextChain([]);
    setEnhancedPrompt("");
    try {
      const { data } = await axios.post(`${API}/api/image/generate`, {
        prompt,
        quality,
        enhance: mode !== "pure",
        mode,
      }, { timeout: 150000 });
      if (data.success) {
        setImageB64(data.image_b64);
        setContextChain(data.context_chain || []);
        setEnhancedPrompt(data.enhanced_prompt || "");
        setShowContext(true);
      } else {
        setError("Generation failed");
      }
    } catch (e) {
      setError(e?.response?.data?.detail || e.message || "Generation failed");
    } finally {
      setLoading(false);
    }
  };

  const { placeholders, thinkingLabel, color: modeColor } = modeConf;
  const visibleTicks = Math.min(thinkingTick + 1, placeholders.length);

  const qualityLabel = {
    high:   "Flux 1.1 Pro Ultra · native 2K (Replicate)",
    medium: "Flux Dev · 1344×768 open-weight (Replicate)",
    low:    "gpt-image-1 · 720p fast",
  }[quality] || "";

  return (
    <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 20 }}>

      {/* ── Left: controls ── */}
      <div style={{ display: "flex", flexDirection: "column", gap: 14 }}>

        {/* Mode selector */}
        <Card style={{ padding: 16 }}>
          <label style={{ ...labelStyle, marginBottom: 10 }}>Generation Mode</label>
          <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 8 }}>
            {IMAGE_MODES.map(m => {
              const active = mode === m.id;
              return (
                <motion.button
                  key={m.id}
                  whileHover={{ scale: 1.02 }}
                  whileTap={{ scale: 0.98 }}
                  onClick={() => {
                    setMode(m.id);
                    setContextChain([]);
                    setEnhancedPrompt("");
                    setImageB64(null);
                    setError(null);
                  }}
                  style={{
                    background: active ? `${m.color}12` : "#0d0d18",
                    border: `1px solid ${active ? m.color : "#1e1e32"}`,
                    borderRadius: 10, padding: "10px 12px",
                    cursor: "pointer", textAlign: "left", transition: "all 0.15s",
                  }}
                >
                  <div style={{ display: "flex", alignItems: "center", gap: 7, marginBottom: 3 }}>
                    <span style={{ fontSize: 18 }}>{m.icon}</span>
                    <span style={{
                      fontSize: 12, fontWeight: 700,
                      color: active ? m.color : "#e8e8f0",
                    }}>
                      {m.label}
                    </span>
                  </div>
                  <div style={{ fontSize: 10, color: "#6b7280", lineHeight: 1.4 }}>
                    {m.desc}
                  </div>
                </motion.button>
              );
            })}
          </div>
        </Card>

        {/* Prompt box */}
        <Card style={{ padding: 16 }}>
          <label style={labelStyle}>
            {mode === "logo" ? "Brand Concept" : mode === "pure" ? "Exact Subject" : "Scene Prompt"}
          </label>
          <textarea
            value={prompt}
            onChange={e => setPrompt(e.target.value)}
            placeholder={modeConf.promptHint}
            style={{ ...inputStyle, height: 140, resize: "vertical" }}
          />
          {(mode === "contextualized" || mode === "pure") && (
            <div style={{ display: "flex", flexWrap: "wrap", gap: 6, marginTop: 8 }}>
              {PRESETS.map(p => (
                <motion.button key={p.label} whileHover={{ scale: 1.03 }}
                  onClick={() => setPrompt(prev => prev + p.suffix)}
                  style={{ ...btnStyle, padding: "4px 10px", fontSize: 11 }}>
                  {p.label}
                </motion.button>
              ))}
            </div>
          )}
        </Card>

        {/* Quality + generate */}
        <Card style={{ padding: 16 }}>
          <label style={labelStyle}>Quality</label>
          <QualityTierSelector tiers={IMAGE_TIERS} selected={quality} onSelect={setQuality} compact />

          {mode === "logo" && quality === "high" && (
            <div style={{
              fontSize: 10, color: "#F59E0B", marginBottom: 10, lineHeight: 1.5,
              padding: "6px 10px", background: "rgba(245,158,11,0.06)",
              border: "1px solid rgba(245,158,11,0.2)", borderRadius: 8,
            }}>
              ℹ Logo mode always uses gpt-image-1 for better flat-design instruction following —
              credits still apply but no Replicate call is made.
            </div>
          )}

          <CreditCostPreview credits={COSTS[quality]} label={qualityLabel} />

          <PrimaryButton
            onClick={generate}
            loading={loading}
            disabled={!prompt.trim()}
            style={{ width: "100%", justifyContent: "center" }}
          >
            {modeConf.icon} Generate — {COSTS[quality]} credits
          </PrimaryButton>

          {error && (
            <div style={{ color: "#FF6B6B", fontSize: 11, marginTop: 10, lineHeight: 1.5 }}>
              {error}
            </div>
          )}

          {/* Animated thinking chain while loading */}
          {loading && thinkingLabel && (
            <div style={{
              marginTop: 14, padding: "12px 14px",
              background: `${modeColor}08`,
              border: `1px solid ${modeColor}28`,
              borderRadius: 10,
            }}>
              <div style={{
                fontSize: 10, color: modeColor, fontWeight: 700, marginBottom: 10,
                textTransform: "uppercase", letterSpacing: "0.1em",
              }}>
                ✦ {thinkingLabel}
              </div>
              {placeholders.slice(0, visibleTicks).map((step, i) => (
                <motion.div
                  key={i}
                  initial={{ opacity: 0, x: -8 }}
                  animate={{ opacity: 1, x: 0 }}
                  transition={{ duration: 0.3 }}
                  style={{
                    display: "flex", gap: 7, alignItems: "flex-start",
                    fontSize: 11, marginBottom: 5, lineHeight: 1.5,
                    color: i < thinkingTick ? "#4a4a6a" : "#c8c8e0",
                  }}
                >
                  <span style={{
                    color: i < thinkingTick ? "#00C853" : modeColor,
                    flexShrink: 0, marginTop: 1,
                  }}>
                    {i < thinkingTick ? "✓" : "›"}
                  </span>
                  {step}
                </motion.div>
              ))}
            </div>
          )}

          {/* Context chain after generation */}
          {!loading && contextChain.length > 0 && (
            <div style={{
              marginTop: 14,
              background: `${modeColor}06`,
              border: `1px solid ${modeColor}22`,
              borderRadius: 10, overflow: "hidden",
            }}>
              <button
                onClick={() => setShowContext(s => !s)}
                style={{
                  width: "100%", background: "none", border: "none",
                  padding: "10px 14px", cursor: "pointer",
                  display: "flex", alignItems: "center", justifyContent: "space-between",
                }}
              >
                <span style={{
                  fontSize: 10, color: modeColor, fontWeight: 700,
                  textTransform: "uppercase", letterSpacing: "0.1em",
                }}>
                  ✦ {thinkingLabel || "Context"}
                </span>
                <span style={{ fontSize: 10, color: "#6b7280" }}>
                  {showContext ? "▲ hide" : "▼ show"}
                </span>
              </button>
              {showContext && (
                <div style={{ padding: "0 14px 14px" }}>
                  {contextChain.map((step, i) => (
                    <div key={i} style={{
                      display: "flex", gap: 7, alignItems: "flex-start",
                      fontSize: 11, color: "#9ca3af", marginBottom: 5, lineHeight: 1.5,
                    }}>
                      <span style={{ color: "#00C853", flexShrink: 0, marginTop: 1 }}>✓</span>
                      {step}
                    </div>
                  ))}
                  {enhancedPrompt && (
                    <div style={{ marginTop: 10, paddingTop: 10, borderTop: "1px solid #1e1e32" }}>
                      <div style={{
                        fontSize: 10, color: "#3a3a50", marginBottom: 5,
                        textTransform: "uppercase", letterSpacing: "0.08em",
                      }}>
                        Prompt sent to model
                      </div>
                      <div style={{
                        fontSize: 10, color: "#6b7280", lineHeight: 1.6,
                        maxHeight: 90, overflowY: "auto",
                      }}>
                        {enhancedPrompt}
                      </div>
                    </div>
                  )}
                </div>
              )}
            </div>
          )}
        </Card>
      </div>

      {/* ── Right: result ── */}
      <Card>
        {imageB64 ? (
          <>
            <img
              src={`data:image/jpeg;base64,${imageB64}`}
              alt="Generated"
              style={{ width: "100%", borderRadius: 8, marginBottom: 12 }}
            />
            <motion.button
              whileHover={{ scale: 1.02 }}
              onClick={() => {
                const a = document.createElement("a");
                a.href = `data:image/jpeg;base64,${imageB64}`;
                a.download = `pyxeloracle_${mode}.jpg`;
                a.click();
              }}
              style={{ ...btnStyle, width: "100%", justifyContent: "center" }}
            >
              ⬇ Download Image
            </motion.button>
          </>
        ) : (
          <div style={{
            minHeight: 400,
            display: "flex", alignItems: "center", justifyContent: "center",
            flexDirection: "column", gap: 14, color: "#2a2a40",
          }}>
            <span style={{ fontSize: 52 }}>{modeConf.icon}</span>
            {loading
              ? <Spinner size={28} />
              : <span style={{ fontSize: 12, color: "#3a3a50" }}>
                  {modeConf.label} — ready to generate
                </span>
            }
          </div>
        )}
      </Card>
    </div>
  );
}

// ═══════════════════════════════════════════════════════════════════════════════
// VOICE MIRROR TAB
// ═══════════════════════════════════════════════════════════════════════════════

// ═══════════════════════════════════════════════════════════════════════════════
// CONVERSATION MODE — Real-time oral exam via WebSocket + mic
// ═══════════════════════════════════════════════════════════════════════════════
function ConversationMode({ profile, onClose }) {
  const USER_ID = "default_user";
  const [status, setStatus] = useState("idle"); // idle|connecting|active|graded|error
  const [profText, setProfText] = useState("");
  const [studentText, setStudentText] = useState("");
  const [grade, setGrade] = useState(null);
  const [topic, setTopic] = useState(profile.topic_reference || "");
  const [professorMode, setProfessorMode] = useState("normal");
  const [studentName, setStudentName] = useState("");
  const [examLanguage, setExamLanguage] = useState("it");
  const [profSpeaking, setProfSpeaking] = useState(false);
  const [micActive, setMicActive] = useState(false);
  const [messages, setMessages] = useState([]);
  const [errorMsg, setErrorMsg] = useState("");

  const wsRef = useRef(null);
  const recorderRef = useRef(null);
  const streamRef = useRef(null);
  const audioQueueRef = useRef([]);
  const playingRef = useRef(false);
  const profSpeakingRef = useRef(false);
  const chunksRef = useRef([]);       // collects Blob pieces for current 5s recording
  const cycleTimerRef = useRef(null); // setTimeout handle for the 5s cycle

  const WS_BASE = (import.meta.env.VITE_API_URL || "http://localhost:8000")
    .replace("https://", "wss://")
    .replace("http://", "ws://");

  // ── Mic / recorder control ─────────────────────────────────────────────────
  // Architecture: record for 5 seconds, stop() to finalize a complete WebM blob,
  // send it, restart. Each finalized blob has a valid EBML header — ffmpeg always succeeds.

  const stopMic = () => {
    if (cycleTimerRef.current) { clearTimeout(cycleTimerRef.current); cycleTimerRef.current = null; }
    if (recorderRef.current) {
      recorderRef.current.ondataavailable = null;
      recorderRef.current.onstop = null;
      try { recorderRef.current.stop(); } catch (_) {}
      recorderRef.current = null;
    }
    try { if (streamRef.current) streamRef.current.getTracks().forEach(t => t.stop()); } catch (_) {}
    streamRef.current = null;
    chunksRef.current = [];
    setMicActive(false);
  };

  const startMic = async () => {
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true, video: false });
      streamRef.current = stream;
      // Don't start recording yet — beginRecordingCycle() does that after
      // the professor's opening greeting finishes playing.
    } catch (e) {
      setStatus("error");
      setErrorMsg("Microphone access denied: " + e.message);
    }
  };

  // isNewTurn=true: sends student_start to reset server transcript.
  // isNewTurn=false: continues recording mid-answer.
  const beginRecordingCycle = useCallback((isNewTurn) => {
    if (cycleTimerRef.current) { clearTimeout(cycleTimerRef.current); cycleTimerRef.current = null; }
    if (recorderRef.current) {
      recorderRef.current.ondataavailable = null;
      recorderRef.current.onstop = null;
      try { recorderRef.current.stop(); } catch (_) {}
      recorderRef.current = null;
    }
    if (!streamRef.current) return;

    if (isNewTurn && wsRef.current?.readyState === WebSocket.OPEN) {
      wsRef.current.send(JSON.stringify({ type: "student_start" }));
    }

    chunksRef.current = [];
    const mimeType = MediaRecorder.isTypeSupported("audio/webm;codecs=opus")
      ? "audio/webm;codecs=opus"
      : MediaRecorder.isTypeSupported("audio/webm")
      ? "audio/webm"
      : "audio/ogg";
    const baseMime = mimeType.split(";")[0];

    const recorder = new MediaRecorder(streamRef.current, { mimeType });
    recorderRef.current = recorder;

    recorder.ondataavailable = (e) => {
      if (e.data.size > 0) chunksRef.current.push(e.data);
    };

    recorder.onstop = async () => {
      const chunks = [...chunksRef.current];
      chunksRef.current = [];

      if (profSpeakingRef.current || !wsRef.current || wsRef.current.readyState !== WebSocket.OPEN) return;
      if (chunks.length === 0) return;

      const blob = new Blob(chunks, { type: baseMime });
      if (blob.size < 1000) return;

      const buf = await blob.arrayBuffer();
      const bytes = new Uint8Array(buf);
      let b64 = "";
      for (let i = 0; i < bytes.length; i += 8192)
        b64 += String.fromCharCode(...bytes.subarray(i, i + 8192));

      wsRef.current.send(JSON.stringify({ type: "audio", data: btoa(b64), mime_type: baseMime }));

      if (!profSpeakingRef.current && streamRef.current) {
        beginRecordingCycle(false);
      }
    };

    recorder.start(); // no timeslice → ondataavailable fires only on stop() → complete blob
    setMicActive(true);

    cycleTimerRef.current = setTimeout(() => {
      if (recorderRef.current === recorder && recorder.state === "recording") {
        recorder.stop();
      }
    }, 5000);
  }, []); // all refs — stable, no deps needed

  // ── Audio queue player ─────────────────────────────────────────────────────
  const playNext = useCallback(() => {
    if (playingRef.current || audioQueueRef.current.length === 0) return;
    playingRef.current = true;
    profSpeakingRef.current = true;
    setProfSpeaking(true);

    // Stop current recording cycle cleanly (discard partial blob)
    if (cycleTimerRef.current) { clearTimeout(cycleTimerRef.current); cycleTimerRef.current = null; }
    if (recorderRef.current) {
      recorderRef.current.ondataavailable = null;
      recorderRef.current.onstop = null;
      try { recorderRef.current.stop(); } catch (_) {}
      recorderRef.current = null;
    }
    chunksRef.current = [];
    setMicActive(false);

    const b64 = audioQueueRef.current.shift();
    const done = () => {
      playingRef.current = false;
      if (audioQueueRef.current.length > 0) {
        playNext();
      } else {
        profSpeakingRef.current = false;
        setProfSpeaking(false);
        beginRecordingCycle(true);
      }
    };
    try {
      const audioCtx = new (window.AudioContext || window.webkitAudioContext)();
      const binStr = atob(b64);
      const bytes = new Uint8Array(binStr.length);
      for (let i = 0; i < binStr.length; i++) bytes[i] = binStr.charCodeAt(i);
      audioCtx.decodeAudioData(bytes.buffer, (buf) => {
        const src = audioCtx.createBufferSource();
        src.buffer = buf;
        src.connect(audioCtx.destination);
        src.onended = () => { audioCtx.close(); done(); };
        src.start(0);
      }, () => { audioCtx.close(); done(); });
    } catch(_) {
      const audio = new Audio("data:audio/mp3;base64," + b64);
      audio.onended = done; audio.onerror = done;
      audio.play().catch(done);
    }
  }, [beginRecordingCycle]);

  const queueAudio = useCallback((b64) => {
    audioQueueRef.current.push(b64);
    playNext();
  }, [playNext]);

  // ── WebSocket message handler ──────────────────────────────────────────────
  const handleMessage = useCallback((event) => {
    let msg;
    try { msg = JSON.parse(event.data); } catch { return; }

    if (msg.type === "ready") {
      setStatus("active");
      setProfText(msg.text);
      setMessages([{ role: "professor", text: msg.text }]);
      // Acquire mic stream first, then queue audio.
      // When the greeting finishes playing, playNext's done() calls
      // beginRecordingCycle(true) which starts the first 5s recording.
      startMic().then(() => {
        if (msg.audio_b64) queueAudio(msg.audio_b64);
      });

    } else if (msg.type === "transcript") {
      setStudentText(msg.text);

    } else if (msg.type === "professor") {
      setProfText(msg.text);
      setStudentText("");
      setMessages(prev => [
        ...prev,
        ...(msg.interrupt ? [{ role: "interrupt", text: "— interrupted —" }] : []),
        { role: "professor", text: msg.text },
      ]);
      if (msg.audio_b64) queueAudio(msg.audio_b64);

    } else if (msg.type === "grade") {
      setGrade(msg.grade);
      setProfText(msg.notes || "");
      setStatus("graded");
      setMessages(prev => [...prev, { role: "professor", text: msg.notes || "" }]);
      if (msg.audio_b64) queueAudio(msg.audio_b64);
      stopMic();

    } else if (msg.type === "error") {
      setStatus("error");
      setErrorMsg(msg.message);
      stopMic();
    }
  }, [queueAudio]);

  // ── Start conversation ─────────────────────────────────────────────────────
  const startConversation = () => {
    setStatus("connecting");
    setMessages([]);
    setProfText("");
    setStudentText("");
    setGrade(null);
    setErrorMsg("");

    const url = `${WS_BASE}/api/mirror/conversation/${USER_ID}/${profile.profile_id}?topic=${encodeURIComponent(topic)}&mode=${professorMode}&language=${examLanguage}&student_name=${encodeURIComponent(studentName)}`;
    const ws = new WebSocket(url);
    wsRef.current = ws;

    ws.onmessage = handleMessage;
    ws.onerror = () => { setStatus("error"); setErrorMsg("WebSocket connection failed"); stopMic(); };
    ws.onclose = (e) => { if (e.code === 4003) { setStatus("error"); setErrorMsg("Profile not analyzed yet — run Metabolize first"); } };
  };

  const signalDone = () => {
    if (wsRef.current?.readyState === WebSocket.OPEN) {
      wsRef.current.send(JSON.stringify({ type: "student_done" }));
      setStudentText("");
    }
  };

  const endExam = () => {
    if (wsRef.current?.readyState === WebSocket.OPEN) {
      wsRef.current.send(JSON.stringify({ type: "end_exam" }));
    }
    stopMic();
  };

  const closeAll = () => {
    stopMic();
    if (wsRef.current) { try { wsRef.current.close(); } catch (_) {} wsRef.current = null; }
    onClose();
  };

  useEffect(() => {
    return () => {
      stopMic();
      if (wsRef.current) { try { wsRef.current.close(); } catch (_) {} }
    };
  }, []);

  // ── Grade color ────────────────────────────────────────────────────────────
  const gradeColor = grade == null ? "#6b7280"
    : grade <= 18 ? "#FF6B6B"
    : grade <= 21 ? "#F59E0B"
    : grade <= 24 ? "#00E5FF"
    : grade <= 27 ? "#6C63FF"
    : "#00C853";

  const gradeLabel = grade == null ? "" : grade <= 18 ? "FAILED"
    : grade <= 21 ? "Sufficient" : grade <= 24 ? "Discrete"
    : grade <= 27 ? "Good" : "Excellent";

  const photo = profile.photo_b64 ? `data:image/jpeg;base64,${profile.photo_b64}` : null;

  return (
    <div style={{
      position: "fixed", inset: 0, zIndex: 100,
      background: "rgba(8,8,15,0.97)", backdropFilter: "blur(12px)",
      display: "flex", flexDirection: "column", alignItems: "center",
      padding: "28px 20px", overflowY: "auto",
    }}>
      {/* Header */}
      <div style={{ width: "100%", maxWidth: 680, display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 24 }}>
        <div style={{ fontSize: 13, color: "#6b7280", display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
          🎙 Oral Exam — <strong style={{ color: "#e8e8f0" }}>{profile.name}</strong>
          {studentName && (
            <span style={{ fontSize: 11, color: "#6C63FF",
              background: "rgba(108,99,255,0.1)", border: "1px solid rgba(108,99,255,0.3)",
              borderRadius: 6, padding: "1px 8px" }}>👤 {studentName}</span>
          )}
          <span style={{ fontSize: 11, color: "#6b7280",
            background: "#0d0d18", border: "1px solid #1e1e32",
            borderRadius: 6, padding: "1px 8px" }}>🌐 {examLanguage.toUpperCase()}</span>
          {professorMode === "traumatize" && (
            <span style={{ fontSize: 11, color: "#FF6B6B",
              background: "rgba(255,107,107,0.1)", border: "1px solid rgba(255,107,107,0.3)",
              borderRadius: 6, padding: "1px 8px", fontWeight: 700 }}>😈 TRAUMATIZE</span>
          )}
        </div>
        <motion.button whileHover={{ scale: 1.05 }} onClick={closeAll}
          style={{ background: "none", border: "1px solid #1e1e32", color: "#6b7280", borderRadius: 8, padding: "4px 14px", cursor: "pointer", fontSize: 12 }}>
          ✕ Exit
        </motion.button>
      </div>

      {/* ── IDLE: setup ── */}
      {status === "idle" && (
        <div style={{ width: "100%", maxWidth: 460, textAlign: "center", marginTop: 40 }}>
          <div style={{ fontSize: 24, fontWeight: 800, marginBottom: 8, color: "#e8e8f0" }}>Real-time Oral Exam</div>
          <div style={{ fontSize: 13, color: "#6b7280", marginBottom: 24, lineHeight: 1.6 }}>
            The professor listens live and can interrupt you mid-sentence.<br />
            Speak naturally — just like a real exam.
          </div>

          <input value={topic} onChange={e => setTopic(e.target.value)}
            placeholder="Exam topic (e.g. Thermodynamics, Chapter 3)..."
            style={{ width: "100%", background: "#0d0d18", border: "1px solid #1e1e32",
              borderRadius: 10, padding: "11px 14px", color: "#e8e8f0",
              fontSize: 14, marginBottom: 10, outline: "none", boxSizing: "border-box" }} />

          <input value={studentName} onChange={e => setStudentName(e.target.value)}
            placeholder="Your name (optional — so the professor doesn't call you Giovanni)"
            style={{ width: "100%", background: "#0d0d18", border: "1px solid #1e1e32",
              borderRadius: 10, padding: "11px 14px", color: "#e8e8f0",
              fontSize: 14, marginBottom: 10, outline: "none", boxSizing: "border-box" }} />

          <select value={examLanguage} onChange={e => setExamLanguage(e.target.value)}
            style={{ width: "100%", background: "#0d0d18", border: "1px solid #1e1e32",
              borderRadius: 10, padding: "11px 14px", color: "#e8e8f0",
              fontSize: 14, marginBottom: 14, outline: "none" }}>
            <option value="it">🇮🇹 Italian</option>
            <option value="en">🇬🇧 English</option>
            <option value="fr">🇫🇷 French</option>
            <option value="de">🇩🇪 German</option>
            <option value="es">🇪🇸 Spanish</option>
            <option value="pt">🇵🇹 Portuguese</option>
            <option value="zh">🇨🇳 Chinese</option>
            <option value="ja">🇯🇵 Japanese</option>
            <option value="ar">🇸🇦 Arabic</option>
          </select>

          <div style={{ display: "flex", gap: 8, marginBottom: 20 }}>
            {[
              { key: "normal",     label: "😌 Normal",     desc: "Patient professor" },
              { key: "traumatize", label: "😈 Traumatize", desc: "Sarcastic & relentless" },
            ].map(({ key, label, desc }) => (
              <motion.button key={key} whileHover={{ scale: 1.02 }}
                onClick={() => setProfessorMode(key)}
                style={{
                  flex: 1, padding: "10px 0",
                  background: professorMode === key
                    ? key === "traumatize" ? "rgba(255,107,107,0.12)" : "rgba(108,99,255,0.12)"
                    : "transparent",
                  border: `1px solid ${professorMode === key
                    ? key === "traumatize" ? "#FF6B6B" : "#6C63FF"
                    : "#1e1e32"}`,
                  borderRadius: 10, cursor: "pointer",
                  color: professorMode === key
                    ? key === "traumatize" ? "#FF6B6B" : "#6C63FF"
                    : "#6b7280",
                  fontSize: 13, fontWeight: professorMode === key ? 700 : 400,
                  display: "flex", flexDirection: "column", alignItems: "center", gap: 2,
                }}>
                <span>{label}</span>
                <span style={{ fontSize: 10, opacity: 0.7 }}>{desc}</span>
              </motion.button>
            ))}
          </div>

          <PrimaryButton onClick={startConversation} style={{ width: "100%", justifyContent: "center" }}>
            🎙 Start Exam
          </PrimaryButton>
          {!profile.persona_summary && (
            <div style={{ color: "#FF6B6B", fontSize: 12, marginTop: 12 }}>⚠ Run Metabolize first to analyze this profile.</div>
          )}
        </div>
      )}

      {/* ── CONNECTING ── */}
      {status === "connecting" && (
        <div style={{ textAlign: "center", marginTop: 80 }}>
          <Spinner size={36} />
          <div style={{ color: "#6b7280", marginTop: 20, fontSize: 14 }}>Connecting to professor...</div>
        </div>
      )}

      {/* ── ACTIVE / GRADED ── */}
      {(status === "active" || status === "graded") && (
        <div style={{ width: "100%", maxWidth: 680, display: "flex", flexDirection: "column", alignItems: "center", gap: 18 }}>

          {/* Professor photo with speaking ring */}
          <div style={{ position: "relative" }}>
            <motion.div
              animate={{ boxShadow: profSpeaking
                ? "0 0 0 5px rgba(108,99,255,0.6), 0 0 40px rgba(108,99,255,0.25)"
                : "0 0 0 2px rgba(108,99,255,0.15)" }}
              transition={{ duration: 0.25 }}
              style={{ width: 150, height: 150, borderRadius: "50%", overflow: "hidden",
                background: "#0d0d18", display: "flex", alignItems: "center", justifyContent: "center" }}>
              {photo
                ? <img src={photo} alt="Professor" style={{ width: "100%", height: "100%", objectFit: "cover" }} />
                : <span style={{ fontSize: 72 }}>👨‍🏫</span>}
            </motion.div>
            {profSpeaking && (
              <motion.div animate={{ scale: [1, 1.3, 1] }} transition={{ repeat: Infinity, duration: 0.7 }}
                style={{ position: "absolute", bottom: 8, right: 8, width: 20, height: 20,
                  borderRadius: "50%", background: "#6C63FF", border: "3px solid #080810" }} />
            )}
          </div>

          {/* Grade banner */}
          {grade !== null && (
            <motion.div initial={{ scale: 0.8, opacity: 0 }} animate={{ scale: 1, opacity: 1 }}
              style={{ textAlign: "center", padding: "16px 48px",
                background: `${gradeColor}12`, border: `2px solid ${gradeColor}`, borderRadius: 16 }}>
              <div style={{ fontSize: 11, color: "#6b7280", marginBottom: 4, textTransform: "uppercase", letterSpacing: "0.1em" }}>Final Grade</div>
              <div style={{ fontSize: 52, fontWeight: 900, color: gradeColor, lineHeight: 1 }}>{grade}/30</div>
              <div style={{ fontSize: 13, color: gradeColor, marginTop: 6, fontWeight: 600 }}>{gradeLabel}</div>
            </motion.div>
          )}

          {/* Professor text panel */}
          <div style={{ width: "100%", background: "#0d0d18", border: "1px solid #1e1e32",
            borderRadius: 14, padding: "16px 20px", minHeight: 80 }}>
            <div style={{ fontSize: 10, color: "#3a3a50", textTransform: "uppercase", letterSpacing: "0.1em", marginBottom: 8 }}>Professor</div>
            <div style={{ fontSize: 14, color: "#e8e8f0", lineHeight: 1.65 }}>{profText || "…"}</div>
          </div>

          {/* Student live transcript */}
          {status === "active" && studentText && (
            <div style={{ width: "100%", background: "rgba(108,99,255,0.06)",
              border: "1px solid rgba(108,99,255,0.25)", borderRadius: 14, padding: "12px 16px" }}>
              <div style={{ fontSize: 10, color: "#6C63FF", textTransform: "uppercase", letterSpacing: "0.1em", marginBottom: 6 }}>
                You (transcribing…)
              </div>
              <div style={{ fontSize: 13, color: "#9ca3af", lineHeight: 1.5 }}>{studentText}</div>
            </div>
          )}

          {/* Mic status */}
          {status === "active" && (
            <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
              <motion.div
                animate={{ scale: micActive && !profSpeaking ? [1, 1.35, 1] : 1, opacity: micActive && !profSpeaking ? 1 : 0.25 }}
                transition={{ repeat: micActive && !profSpeaking ? Infinity : 0, duration: 1.1 }}
                style={{ width: 10, height: 10, borderRadius: "50%", background: micActive && !profSpeaking ? "#00C853" : "#6b7280" }} />
              <span style={{ fontSize: 12, color: "#6b7280" }}>
                {profSpeaking ? "Professor speaking — mic paused" : micActive ? "Mic active — speak now" : "Mic paused"}
              </span>
            </div>
          )}

          {/* Controls */}
          {status === "active" && (
            <div style={{ display: "flex", gap: 10, width: "100%" }}>
              <motion.button whileHover={{ scale: 1.02 }} onClick={signalDone}
                style={{ flex: 1, background: "rgba(108,99,255,0.1)", border: "1px solid rgba(108,99,255,0.35)",
                  borderRadius: 10, padding: "11px 0", color: "#6C63FF", cursor: "pointer", fontWeight: 700, fontSize: 13 }}>
                ✓ Done answering
              </motion.button>
              <motion.button whileHover={{ scale: 1.02 }} onClick={endExam}
                style={{ flex: 1, background: "rgba(255,107,107,0.08)", border: "1px solid rgba(255,107,107,0.3)",
                  borderRadius: 10, padding: "11px 0", color: "#FF6B6B", cursor: "pointer", fontWeight: 700, fontSize: 13 }}>
                ⏹ End & Grade
              </motion.button>
            </div>
          )}

          {/* Conversation log */}
          {messages.length > 0 && (
            <div style={{ width: "100%", maxHeight: 220, overflowY: "auto",
              background: "#060610", border: "1px solid #0d0d18", borderRadius: 12, padding: "10px 14px" }}>
              <div style={{ fontSize: 10, color: "#3a3a50", textTransform: "uppercase", letterSpacing: "0.1em", marginBottom: 8 }}>Transcript</div>
              {messages.map((m, i) => (
                <div key={i} style={{ fontSize: 11, lineHeight: 1.5, marginBottom: 6,
                  color: m.role === "professor" ? "#6C63FF" : m.role === "interrupt" ? "#F59E0B" : "#6b7280" }}>
                  {m.role === "professor" ? "🎓 " : m.role === "interrupt" ? "✋ " : "🧑 "}
                  {m.text}
                </div>
              ))}
            </div>
          )}
        </div>
      )}

      {/* ── ERROR ── */}
      {status === "error" && (
        <div style={{ textAlign: "center", marginTop: 60 }}>
          <div style={{ fontSize: 40, marginBottom: 16 }}>⚠</div>
          <div style={{ fontSize: 14, color: "#FF6B6B", maxWidth: 400 }}>{errorMsg}</div>
          <motion.button whileHover={{ scale: 1.02 }} onClick={() => setStatus("idle")}
            style={{ marginTop: 20, background: "none", border: "1px solid #FF6B6B",
              borderRadius: 8, padding: "8px 24px", color: "#FF6B6B", cursor: "pointer", fontSize: 13 }}>
            Try again
          </motion.button>
        </div>
      )}
    </div>
  );
}


function VoiceMirrorTab({ onUseCredit }) {
  const USER_ID = "default_user";
  const [profiles, setProfiles] = useState([]);
  const [activeProfile, setActiveProfile] = useState(null);
  const STORAGE_KEY = 'voicemirror_active_profile_id';
  const [newName, setNewName] = useState("");
  const [uploading, setUploading] = useState(false);
  const [analyzing, setAnalyzing] = useState(false);
  const [uploadStatus, setUploadStatus] = useState(null);
  const [uploadTier, setUploadTier] = useState("standard"); // "budget", "standard", "premium"
  const [newTopic, setNewTopic] = useState("");
  const [newAvgGrade, setNewAvgGrade] = useState("");

  // Chat state
  const [chatInput, setChatInput] = useState("");
  const [chatMessages, setChatMessages] = useState([]);
  const [chatLoading, setChatLoading] = useState(false);
  const [chatMode, setChatMode] = useState("freeform"); // "freeform", "oral_exam", "explain_topic"
  const [conversationOpen, setConversationOpen] = useState(false);
  const currentChatModeRef = useRef("freeform"); // kept in sync for async loadProfile

  const [chatTopic, setChatTopic] = useState("");
  const [avatarEnabled, setAvatarEnabled] = useState(false);
  const [avatarTier, setAvatarTier] = useState("premium"); // "premium","fish_default","fish_reference","fish_humanized","budget","elevenlabs_cloned","elevenlabs_v3","hume"
  const [voiceStyle, setVoiceStyle] = useState("native"); // "native"|"professor"|"friendly"|"lazy"
  const [restrictedMemory, setRestrictedMemory] = useState(false); // only uploaded material

  // Phase toggle
  const [phase, setPhase] = useState("analyze"); // "analyze" or "chat"
  const [pasteText, setPasteText] = useState("");
  const [pasteLabel, setPasteLabel] = useState("");

  const loadProfiles = async () => {
    try {
      const { data } = await axios.get(`${API}/api/mirror/profiles/${USER_ID}`);
      setProfiles(data);
    } catch(e) { console.error(e); }
  };

  const loadProfile = async (id) => {
    try {
      const { data } = await axios.get(`${API}/api/mirror/profile/${USER_ID}/${id}`);
      setActiveProfile(data);
      setVoiceStyle(data.voice_style || "native");
      localStorage.setItem(STORAGE_KEY, id);
      // Restore persisted chat history from backend (mode-aware)
      try {
        const mode = currentChatModeRef.current || "freeform";
        const { data: hist } = await axios.get(`${API}/api/mirror/chat-history/${USER_ID}/${id}?last_n=50&mode=${mode}`);
        const restored = (hist.history || []).map(h => ([
          { role: "user", text: h.question },
          { role: "persona", text: h.answer, question: h.question },
        ])).flat();
        setChatMessages(restored);
      } catch(_) { setChatMessages([]); }
    } catch(e) { console.error(e); }
  };

  useEffect(() => {
    loadProfiles().then(() => {
      const savedId = localStorage.getItem(STORAGE_KEY);
      if (savedId) loadProfile(savedId);
    });
  }, []);

  const createProfile = async () => {
    if (!newName.trim()) return;
    try {
      const { data } = await axios.post(`${API}/api/mirror/profile`, {
        user_id: USER_ID, name: newName.trim(), topic_reference: newTopic.trim(),
        avg_exam_grade: newAvgGrade ? parseInt(newAvgGrade) : null,
      });
      setNewName("");
      setNewTopic("");
      setNewAvgGrade("");
      await loadProfiles();
      setActiveProfile(data);
    } catch(e) { alert("Failed: " + (e?.response?.data?.detail || e.message)); }
  };

  const uploadFile = async (files) => {
    if (!activeProfile || !files || files.length === 0) return;
    setUploading(true);
    setUploadStatus(null);

    const tierEndpoint = uploadTier === "budget"
      ? `${API}/api/mirror/upload-text/${USER_ID}/${activeProfile.profile_id}`
      : uploadTier === "premium"
        ? `${API}/api/mirror/upload-premium/${USER_ID}/${activeProfile.profile_id}`
        : `${API}/api/mirror/upload-standard/${USER_ID}/${activeProfile.profile_id}`;

    const results = [];
    for (let i = 0; i < files.length; i++) {
      setUploadStatus({ status: "uploading", current: i + 1, total: files.length, filename: files[i].name });
      const form = new FormData();
      form.append("file", files[i]);
      try {
        const { data } = await axios.post(tierEndpoint, form, { timeout: 600000 });
        results.push({ ...data, filename: files[i].name });
      } catch(e) {
        results.push({ status: "failed", filename: files[i].name, error: e?.response?.data?.detail || e.message });
      }
    }
    await loadProfile(activeProfile.profile_id);

    // Show summary
    const succeeded = results.filter(r => r.status !== "failed").length;
    const failed = results.filter(r => r.status === "failed");
    const totalCredits = results.reduce((s, r) => s + (r.credits_charged || 0), 0);
    const totalWords = results.reduce((s, r) => s + (r.word_count || 0), 0);
    const lastGood = results.find(r => r.status !== "failed") || {};

    setUploadStatus({
      ...lastGood,
      status: "batch_complete",
      files_processed: files.length,
      files_succeeded: succeeded,
      files_failed: failed.length,
      failed_files: failed.map(f => f.filename),
      total_credits_charged: totalCredits,
      total_word_count: totalWords,
    });
    setUploading(false);
  };

  const pasteTextSubmit = async () => {
    if (!activeProfile || !pasteText.trim()) return;
    if (!onUseCredit("mirror_paste", 1)) return;
    setUploading(true);
    setUploadStatus(null);
    try {
      const { data } = await axios.post(
        `${API}/api/mirror/paste/${USER_ID}/${activeProfile.profile_id}`,
        { text: pasteText.trim(), source_label: pasteLabel.trim() || "Pasted text" },
        { timeout: 30000 }
      );
      setUploadStatus(data);
      setPasteText("");
      setPasteLabel("");
      await loadProfile(activeProfile.profile_id);
    } catch(e) {
      alert("Paste failed: " + (e?.response?.data?.detail || e.message));
    } finally { setUploading(false); }
  };

  const metabolize = async () => {
    if (!activeProfile) return;
    if (!onUseCredit("mirror_metabolize", 8)) return;
    setAnalyzing(true);
    try {
      const { data } = await axios.post(
        `${API}/api/mirror/metabolize/${USER_ID}/${activeProfile.profile_id}`,
        {}, { timeout: 180000 }
      );
      await loadProfile(activeProfile.profile_id);
    } catch(e) {
      alert("Analysis failed: " + (e?.response?.data?.detail || e.message));
    } finally { setAnalyzing(false); }
  };

  // Keep ref in sync; reload history when mode or profile changes
  useEffect(() => {
    currentChatModeRef.current = chatMode;
    if (activeProfile?.profile_id) {
      axios.get(`${API}/api/mirror/chat-history/${USER_ID}/${activeProfile.profile_id}?last_n=50&mode=${chatMode}`)
        .then(({ data: hist }) => {
          const restored = (hist.history || []).map(h => ([
            { role: "user", text: h.question },
            { role: "persona", text: h.answer, question: h.question },
          ])).flat();
          setChatMessages(restored);
        }).catch(() => setChatMessages([]));
    }
  }, [chatMode, activeProfile?.profile_id]);

  const clearChat = async () => {
    setChatMessages([]);
    try {
      await axios.delete(`${API}/api/mirror/chat-history/${USER_ID}/${activeProfile?.profile_id}?mode=${chatMode}`);
    } catch(e) { console.error("Clear history failed:", e); }
  };

  useEffect(() => {
    if (!activeProfile?.profile_id) return;
    axios.post(`${API}/api/mirror/voice-style/${USER_ID}/${activeProfile.profile_id}?style=${voiceStyle}`)
      .catch(() => {});
  }, [voiceStyle, activeProfile?.profile_id]);

  const sendChat = async () => {
    if (!chatInput.trim() || !activeProfile) return;
    if (!onUseCredit("mirror_chat", 1)) return;
    const question = chatInput.trim();
    setChatInput("");
    setChatMessages(prev => [...prev, { role: "user", text: question }]);
    setChatLoading(true);
    try {
      const { data } = await axios.post(
        `${API}/api/mirror/chat/${USER_ID}/${activeProfile.profile_id}`,
        {
          question,
          mode: chatMode,
          mode_context: chatTopic || activeProfile.topic_reference || "",
          avatar: avatarEnabled,
          avatar_tier: avatarTier,
          restricted_memory: restrictedMemory,
        },
        { timeout: avatarEnabled ? 180000 : 60000 }
      );
      setChatMessages(prev => [...prev, {
        role: "persona", text: data.answer, question,
        grade: data.grade, grade_notes: data.grade_notes, mode: data.mode,
        video_b64: data.avatar_video_b64, audio_b64: data.avatar_audio_b64,
      }]);
    } catch(e) {
      setChatMessages(prev => [...prev, { role: "error", text: e?.response?.data?.detail || e.message }]);
    } finally { setChatLoading(false); }
  };

  const sendFeedback = async (msg, rating) => {
    try {
      await axios.post(
        `${API}/api/mirror/feedback/${USER_ID}/${activeProfile.profile_id}`,
        { question: msg.question, answer: msg.text, rating }
      );
      setChatMessages(prev => prev.map(m =>
        m === msg ? { ...m, feedback: rating } : m
      ));
    } catch(e) { console.error(e); }
  };

  const uploadPhoto = async (file) => {
    if (!activeProfile) return;
    const form = new FormData();
    form.append("file", file);
    try {
      await axios.post(
        `${API}/api/mirror/photo/${USER_ID}/${activeProfile.profile_id}`,
        form, { timeout: 30000 }
      );
      await loadProfile(activeProfile.profile_id);
    } catch(e) { alert("Photo upload failed: " + (e?.response?.data?.detail || e.message)); }
  };

  const cloneVoice = async (force = false, mode = "accent") => {
    if (!activeProfile) return;
    const params = new URLSearchParams();
    if (force) params.set("force", "true");
    if (mode) params.set("mode", mode);
    const query = params.toString();
    try {
      const { data } = await axios.post(
        `${API}/api/mirror/clone-voice/${USER_ID}/${activeProfile.profile_id}${query ? `?${query}` : ""}`,
        {}, { timeout: 120000 }
      );
      await loadProfile(activeProfile.profile_id);
      const label = mode === "default" ? "Fish default voice" : "Fish voice";
      alert(data.status === "already_cloned" ? `${label} already cloned!` : `${label} cloned successfully!`);
    } catch(e) { alert("Voice cloning failed: " + (e?.response?.data?.detail || e.message)); }
  };

  const cloneVoiceElevenLabs = async () => {
    if (!activeProfile) return;
    try {
      const { data } = await axios.post(
        `${API}/api/mirror/clone-voice-elevenlabs/${USER_ID}/${activeProfile.profile_id}`,
        {}, { timeout: 120000 }
      );
      await loadProfile(activeProfile.profile_id);
      alert(data.status === "already_cloned" ? "ElevenLabs voice already cloned!" : "ElevenLabs voice cloned! Expressiveness is now active.");
    } catch(e) { alert("ElevenLabs cloning failed: " + (e?.response?.data?.detail || e.message)); }
  };

  // ── Radar Chart (SVG hexagon) ──────────────────────────────────────────
  const RadarChart = ({ radar }) => {
    if (!radar) return null;
    const axes = [
      { key: "creativity", label: "Creativity" },
      { key: "listening_ability", label: "Listening" },
      { key: "example_usage", label: "Examples" },
      { key: "visual_references", label: "Visuals" },
      { key: "slide_independence", label: "Slide Indep." },
      { key: "topic_focus", label: "Focus" },
    ];
    const cx = 200, cy = 200, maxR = 150;
    const angleStep = (2 * Math.PI) / 6;

    const getPoint = (i, value) => {
      const angle = angleStep * i - Math.PI / 2;
      const r = (value / 100) * maxR;
      return { x: cx + r * Math.cos(angle), y: cy + r * Math.sin(angle) };
    };

    const rings = [25, 50, 75, 100].map(v => {
      const pts = axes.map((_, i) => getPoint(i, v));
      return pts.map(p => `${p.x},${p.y}`).join(" ");
    });

    const dataPoints = axes.map((a, i) => getPoint(i, radar[a.key] || 0));
    const dataPoly = dataPoints.map(p => `${p.x},${p.y}`).join(" ");

    const labelPoints = axes.map((a, i) => {
      const p = getPoint(i, 118);
      return { ...p, label: a.label, value: radar[a.key] || 0 };
    });

    return (
      <svg viewBox="0 0 400 400" style={{ width: "100%", maxWidth: 400 }}>
        {rings.map((pts, i) => (
          <polygon key={i} points={pts} fill="none" stroke="#1e1e32" strokeWidth={1} />
        ))}
        {axes.map((_, i) => {
          const p = getPoint(i, 100);
          return <line key={i} x1={cx} y1={cy} x2={p.x} y2={p.y} stroke="#1e1e32" strokeWidth={1} />;
        })}
        <polygon points={dataPoly} fill="rgba(108, 99, 255, 0.25)" stroke="#6C63FF" strokeWidth={2.5} />
        {dataPoints.map((p, i) => (
          <circle key={i} cx={p.x} cy={p.y} r={4} fill="#6C63FF" />
        ))}
        {labelPoints.map((p, i) => (
          <g key={i}>
            <text x={p.x} y={p.y - 8} textAnchor="middle" fill="#9ca3af" fontSize={11} fontWeight={600}>
              {p.label}
            </text>
            <text x={p.x} y={p.y + 8} textAnchor="middle" fill="#6C63FF" fontSize={13} fontWeight={800}>
              {p.value}
            </text>
          </g>
        ))}
      </svg>
    );
  };

  // ── RENDER ─────────────────────────────────────────────────────────────
  if (!activeProfile) {
    return (
      <div>
        <h2 style={{ fontSize: 22, fontWeight: 800, marginBottom: 4 }}>🪞 Voice Mirror</h2>
        <p style={{ color: "#6b7280", fontSize: 13, marginBottom: 24 }}>
          Upload recordings of yourself speaking. AI analyzes your style, then answers questions as you would.
        </p>

        <Card>
          <div style={{ display: "flex", gap: 8, marginBottom: 8 }}>
            <input value={newName} onChange={e => setNewName(e.target.value)}
              onKeyDown={e => e.key === "Enter" && createProfile()}
              placeholder="Profile name (e.g. My Lectures)" style={inputStyle} />
            <motion.button whileHover={{ scale: 1.02 }} onClick={createProfile}
              style={{ ...btnStyle, background: "#6C63FF", color: "#fff", whiteSpace: "nowrap" }}>
              + New Profile
            </motion.button>
          </div>
          <input value={newTopic} onChange={e => setNewTopic(e.target.value)}
            placeholder="Topic/course (e.g. Thermodynamics 101) — helps detect off-topic moments"
            style={{ ...inputStyle, marginBottom: 8, fontSize: 11 }} />
          <input value={newAvgGrade} onChange={e => setNewAvgGrade(e.target.value.replace(/\D/g, "").slice(0, 2))}
            placeholder="Average exam grade this professor gives (0-30) — calibrates oral exam strictness"
            style={{ ...inputStyle, marginBottom: 16, fontSize: 11 }} />

          {profiles.length === 0 ? (
            <div style={{ color: "#3a3a50", fontSize: 13 }}>No profiles yet — create one above</div>
          ) : profiles.map(p => (
            <motion.div key={p.profile_id} whileHover={{ borderColor: "#6C63FF" }}
              onClick={() => loadProfile(p.profile_id)}
              style={{ background: "#0d0d18", border: "1px solid #1e1e32", borderRadius: 10,
                padding: 12, marginBottom: 10, cursor: "pointer", transition: "border-color 0.2s" }}>
              <div style={{ fontWeight: 700, color: "#e8e8f0", fontSize: 13 }}>{p.name}</div>
              <div style={{ display: "flex", gap: 12, marginTop: 6 }}>
                <span style={{ fontSize: 11, color: "#6b7280" }}>{p.transcript_count || 0} recordings</span>
                <span style={{ fontSize: 11, color: "#6b7280" }}>{(p.total_minutes || 0).toFixed(0)} min</span>
                <span style={{ fontSize: 11, color: p.radar ? "#00C853" : "#FF6B6B" }}>
                  {p.radar ? "✓ Analyzed" : "Not analyzed"}
                </span>
              </div>
            </motion.div>
          ))}
        </Card>
      </div>
    );
  }

  return (
    <div>
      <div style={{ display: "flex", alignItems: "center", gap: 12, marginBottom: 20 }}>
        <motion.button whileHover={{ scale: 1.02 }}
          onClick={() => { setActiveProfile(null); loadProfiles(); setChatMessages([]); }}
          style={btnStyle}>← Back</motion.button>
        <div>
          <div style={{ fontWeight: 800, fontSize: 18 }}>🪞 {activeProfile.name}</div>
          <div style={{ fontSize: 12, color: "#6b7280" }}>
            {activeProfile.transcript_count || 0} recordings · {(activeProfile.total_minutes || 0).toFixed(0)} min total
          </div>
        </div>
        <div style={{ marginLeft: "auto", display: "flex", gap: 6 }}>
          <motion.button whileHover={{ scale: 1.02 }}
            onClick={() => setPhase("analyze")}
            style={{ ...btnStyle, background: phase === "analyze" ? "#6C63FF" : "#1e1e32",
              color: phase === "analyze" ? "#fff" : "#e8e8f0" }}>
            📊 Analyze
          </motion.button>
          <motion.button whileHover={{ scale: 1.02 }}
            onClick={() => setPhase("chat")}
            disabled={!activeProfile.radar}
            style={{ ...btnStyle, background: phase === "chat" ? "#6C63FF" : "#1e1e32",
              color: phase === "chat" ? "#fff" : "#e8e8f0",
              opacity: activeProfile.radar ? 1 : 0.4 }}>
            💬 Ask Me
          </motion.button>
        </div>
      </div>

      {conversationOpen && activeProfile && (
        <ConversationMode profile={activeProfile} onClose={() => setConversationOpen(false)} />
      )}

      {activeProfile?.persona_summary && (
        <motion.button
          whileHover={{ scale: 1.02 }}
          onClick={() => setConversationOpen(true)}
          style={{
            width: "100%", marginBottom: 16,
            background: "linear-gradient(135deg, rgba(108,99,255,0.12), rgba(0,229,255,0.08))",
            border: "1px solid rgba(108,99,255,0.35)", borderRadius: 10,
            padding: "11px 16px", color: "#6C63FF", cursor: "pointer",
            fontWeight: 700, fontSize: 13, textAlign: "left",
            display: "flex", alignItems: "center", gap: 10,
          }}>
          🎙 Start Real-time Oral Exam
          <span style={{ fontSize: 11, color: "#6b7280", fontWeight: 400 }}>Live mic · professor can interrupt</span>
        </motion.button>
      )}

      {phase === "analyze" ? (
        <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 20 }}>
          {/* Left: Upload + Controls */}
          <Card>
            {/* Ideal input guidance */}
            <div style={{ background: "#6C63FF10", border: "1px solid #6C63FF30", borderRadius: 8,
              padding: 10, marginBottom: 16, fontSize: 11, color: "#9ca3af" }}>
              <div style={{ color: "#6C63FF", fontWeight: 700, marginBottom: 4 }}>Ideal input</div>
              3–5 hours of recordings across different sessions gives the best profile.
              More than 8 hours has diminishing returns. Audio/video captures filler words,
              pacing, and stutters that text alone misses.
            </div>

            {/* Tier selector */}
            <label style={labelStyle}>Quality Tier</label>
            <div style={{ display: "flex", gap: 6, marginBottom: 16 }}>
              {[
                { id: "budget", label: "📝 Budget", desc: "Text files only", color: "#6b7280" },
                { id: "standard", label: "🎙 Standard", desc: "25% sampled + speakers", color: "#6C63FF" },
                { id: "premium", label: "🎬 Premium", desc: "Full + slides", color: "#F59E0B" },
              ].map(t => (
                <motion.button key={t.id} whileHover={{ scale: 1.02 }}
                  onClick={() => setUploadTier(t.id)}
                  style={{ ...btnStyle, flex: 1, textAlign: "center",
                    background: uploadTier === t.id ? t.color + "20" : "#0d0d18",
                    border: `1px solid ${uploadTier === t.id ? t.color : "#1e1e32"}`,
                    color: uploadTier === t.id ? t.color : "#6b7280" }}>
                  <div style={{ fontWeight: 700, fontSize: 12 }}>{t.label}</div>
                  <div style={{ fontSize: 9, marginTop: 2 }}>{t.desc}</div>
                </motion.button>
              ))}
            </div>

            {uploadTier === "budget" ? (
              <div>
                <label style={labelStyle}>Upload Text File</label>
                <p style={{ fontSize: 11, color: "#6b7280", marginBottom: 8 }}>
                  Supports .txt, .pdf, .docx, .md — no audio processing. 1 credit flat.
                </p>
                <p style={{ fontSize: 11, color: "#FF6B6B", marginBottom: 12 }}>
                  ⚠ No filler words, pacing, speaker detection, or stutter data.
                </p>
                <input type="file" multiple accept=".txt,.pdf,.docx,.doc,.md,.rtf"
                  onChange={e => e.target.files.length > 0 && uploadFile(Array.from(e.target.files))}
                  disabled={uploading}
                  style={{ fontSize: 12, color: "#9ca3af", marginBottom: 12 }} />
              </div>
            ) : uploadTier === "standard" ? (
              <div>
                <label style={labelStyle}>Upload Recording</label>
                <p style={{ fontSize: 11, color: "#6b7280", marginBottom: 8 }}>
                  MP4, MP3, WAV, M4A, MOV supported. Smart-sampled: only ~25% is transcribed.
                  Skips intro/outro, samples middle + near-end for fatigue.
                </p>
                <p style={{ fontSize: 11, color: "#6C63FF", marginBottom: 8 }}>
                  Cost: ~1 credit per sampled minute. A 3h lecture ≈ 50 credits ($0.50).
                </p>
                <p style={{ fontSize: 11, color: "#00C853", marginBottom: 12 }}>
                  ✓ Includes speaker detection (teacher vs students) + filler/pacing analysis.
                </p>
                <input type="file" multiple accept="video/*,audio/*,.mp4,.mp3,.wav,.m4a,.webm,.ogg,.flac,.mov,.mkv"
                  onChange={e => e.target.files.length > 0 && uploadFile(Array.from(e.target.files))}
                  disabled={uploading}
                  style={{ fontSize: 12, color: "#9ca3af", marginBottom: 12 }} />
              </div>
            ) : (
              <div>
                <label style={labelStyle}>Upload Recording (Full Quality)</label>
                <p style={{ fontSize: 11, color: "#6b7280", marginBottom: 8 }}>
                  Full transcription of every minute. If video: also detects slides via keyframes.
                </p>
                <p style={{ fontSize: 11, color: "#F59E0B", marginBottom: 8 }}>
                  Cost: 1 credit/min + 1 credit per 5 keyframes. A 3h video ≈ 187 credits ($1.87).
                </p>
                <p style={{ fontSize: 11, color: "#00C853", marginBottom: 12 }}>
                  ✓ Full speaker detection + pacing + slide content OCR (compares speech to slides).
                </p>
                <input type="file" multiple accept="video/*,audio/*,.mp4,.mp3,.wav,.m4a,.webm,.ogg,.flac,.mov,.mkv"
                  onChange={e => e.target.files.length > 0 && uploadFile(Array.from(e.target.files))}
                  disabled={uploading}
                  style={{ fontSize: 12, color: "#9ca3af", marginBottom: 12 }} />
              </div>
            )}

            {uploading && (
              <div style={{ color: "#F59E0B", fontSize: 12 }}>
                ⏳ {uploadStatus?.current && uploadStatus?.total > 1
                  ? `Processing file ${uploadStatus.current}/${uploadStatus.total}: ${uploadStatus.filename}...`
                  : uploadTier === "budget" ? "Extracting text..." :
                    uploadTier === "standard" ? "Compressing, sampling, transcribing, diarizing..." :
                    "Full transcription + diarization + slide detection..."
                } Large files may take several minutes.
              </div>
            )}

            {/* Paste text option (always available at any tier) */}
            <div style={{ marginTop: 12, borderTop: "1px solid #1e1e32", paddingTop: 12 }}>
              <details>
                <summary style={{ fontSize: 11, color: "#6b7280", cursor: "pointer" }}>
                  📝 Or paste text directly (1 credit, any tier)
                </summary>
                <div style={{ marginTop: 8 }}>
                  <input value={pasteLabel} onChange={e => setPasteLabel(e.target.value)}
                    placeholder="Source label (e.g. Lecture 3 — Thermodynamics)"
                    style={{ ...inputStyle, marginBottom: 8, fontSize: 11 }} />
                  <textarea value={pasteText} onChange={e => setPasteText(e.target.value)}
                    placeholder="Paste transcript text here..."
                    style={{ ...inputStyle, height: 100, resize: "vertical", fontSize: 11 }} />
                  <motion.button whileHover={{ scale: 1.02 }} onClick={pasteTextSubmit}
                    disabled={uploading || !pasteText.trim()}
                    style={{ ...btnStyle, background: "#6C63FF", color: "#fff", width: "100%",
                      marginTop: 6, fontSize: 11, opacity: pasteText.trim() ? 1 : 0.4 }}>
                    📝 Save Text (1 credit)
                  </motion.button>
                </div>
              </details>
            </div>

            {/* Upload result with pacing + speaker metrics */}
            {uploadStatus && uploadStatus.status !== "uploading" && (
              <div style={{ background: "#0d0d18", borderRadius: 8, padding: 10, marginTop: 12, fontSize: 12 }}>
                {uploadStatus.status === "batch_complete" && (
                  <div style={{ color: "#00C853", fontWeight: 700, marginBottom: 4 }}>
                    ✓ Batch complete: {uploadStatus.files_succeeded}/{uploadStatus.files_processed} files processed
                    {uploadStatus.total_credits_charged > 0 && ` — ${uploadStatus.total_credits_charged} credits total`}
                    {uploadStatus.total_word_count > 0 && ` — ${uploadStatus.total_word_count} words`}
                    {uploadStatus.files_failed > 0 && (
                      <div style={{ color: "#FF6B6B", fontWeight: 400, marginTop: 4 }}>
                        Failed: {uploadStatus.failed_files.join(", ")}
                      </div>
                    )}
                  </div>
                )}
                <div style={{ color: uploadStatus.status === "batch_complete" ? "#6b7280" : "#00C853", fontWeight: uploadStatus.status === "batch_complete" ? 400 : 700 }}>
                  {uploadStatus.status !== "batch_complete" && (
                    <>✓ {uploadStatus.status === "transcribed" ? "Transcribed" : "Saved"}
                    {uploadStatus.tier && ` (${uploadStatus.tier})`}
                    {uploadStatus.credits_charged != null && ` — ${uploadStatus.credits_charged} credits`}</>
                  )}
                  {uploadStatus.word_count && uploadStatus.status !== "batch_complete" && (
                    <span> · {uploadStatus.word_count} words</span>
                  )}
                  {uploadStatus.duration_min && <span> · {uploadStatus.duration_min || uploadStatus.total_duration_min} min</span>}
                  {uploadStatus.sampled_min && <span> · {uploadStatus.sampled_min} min sampled</span>}
                  {uploadStatus.slides_detected > 0 && <span> · {uploadStatus.slides_detected} slides</span>}
                </div>
                {uploadStatus.pacing && (
                  <div style={{ marginTop: 8, borderTop: "1px solid #1e1e32", paddingTop: 8 }}>
                    <div style={{ color: "#6C63FF", fontWeight: 700, fontSize: 10, marginBottom: 4 }}>PACING METRICS</div>
                    <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 4, fontSize: 11, color: "#9ca3af" }}>
                      <span>Speaking rate: {uploadStatus.pacing.words_per_minute} wpm</span>
                      <span>Filler rate: {uploadStatus.pacing.filler_rate_pct}%</span>
                      <span>Pauses: {uploadStatus.pacing.pause_count} (avg {uploadStatus.pacing.avg_pause_sec}s)</span>
                      <span>Pace variability: {uploadStatus.pacing.pace_variability}</span>
                    </div>
                    {uploadStatus.pacing.top_fillers && uploadStatus.pacing.top_fillers.length > 0 && (
                      <div style={{ fontSize: 11, color: "#F59E0B", marginTop: 4 }}>
                        Top fillers: {uploadStatus.pacing.top_fillers.map(f => `"${f.word}" (${f.count}x)`).join(", ")}
                      </div>
                    )}
                  </div>
                )}
                {uploadStatus.speakers && uploadStatus.speakers.available && (
                  <div style={{ marginTop: 8, borderTop: "1px solid #1e1e32", paddingTop: 8 }}>
                    <div style={{ color: "#00E5FF", fontWeight: 700, fontSize: 10, marginBottom: 4 }}>SPEAKER DETECTION</div>
                    <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 4, fontSize: 11, color: "#9ca3af" }}>
                      <span>Teacher speaking: {uploadStatus.speakers.teacher_pct}%</span>
                      <span>Students detected: {uploadStatus.speakers.student_count}</span>
                      <span>Student interventions: {uploadStatus.speakers.total_student_interventions}</span>
                      <span>Q&A moments: {uploadStatus.speakers.qa_moments_detected}</span>
                    </div>
                  </div>
                )}
                {uploadStatus.note && (
                  <div style={{ fontSize: 10, color: "#F59E0B", marginTop: 4 }}>{uploadStatus.note}</div>
                )}
                <div style={{ color: "#9ca3af", marginTop: 6, fontStyle: "italic" }}>
                  {uploadStatus.preview}
                </div>
              </div>
            )}

            <div style={{ marginTop: 24, borderTop: "1px solid #1e1e32", paddingTop: 16 }}>
              <motion.button whileHover={{ scale: 1.02 }} onClick={metabolize}
                disabled={analyzing || (activeProfile.transcript_count || 0) === 0}
                style={{ ...btnStyle, background: "#6C63FF", color: "#fff", width: "100%",
                  padding: "12px", fontSize: 14, fontWeight: 700,
                  opacity: (activeProfile.transcript_count || 0) > 0 ? 1 : 0.4 }}>
                {analyzing ? "⏳ Analyzing with GPT-4o..." : "🧠 Metabolize — Analyze My Style (8 credits)"}
              </motion.button>
              <p style={{ fontSize: 10, color: "#3a3a50", marginTop: 6, textAlign: "center" }}>
                Runs 2 GPT-4o passes: radar scoring + persona extraction
              </p>
            </div>

            {activeProfile.style_notes && (
              <div style={{ marginTop: 20 }}>
                <label style={labelStyle}>Style Notes</label>
                {activeProfile.style_notes.strengths && (
                  <div style={{ marginBottom: 8 }}>
                    <span style={{ fontSize: 11, color: "#00C853", fontWeight: 700 }}>Strengths: </span>
                    <span style={{ fontSize: 12, color: "#9ca3af" }}>{activeProfile.style_notes.strengths.join(", ")}</span>
                  </div>
                )}
                {activeProfile.style_notes.weaknesses && (
                  <div style={{ marginBottom: 8 }}>
                    <span style={{ fontSize: 11, color: "#FF6B6B", fontWeight: 700 }}>Weaknesses: </span>
                    <span style={{ fontSize: 12, color: "#9ca3af" }}>{activeProfile.style_notes.weaknesses.join(", ")}</span>
                  </div>
                )}
                {activeProfile.style_notes.overall_summary && (
                  <div style={{ fontSize: 12, color: "#e8e8f0", marginTop: 8, fontStyle: "italic" }}>
                    {activeProfile.style_notes.overall_summary}
                  </div>
                )}
                {activeProfile.strictness_score != null && (
                  <div style={{ marginTop: 12, padding: 8, background: "#0d0d18", borderRadius: 6 }}>
                    <span style={{ fontSize: 11, fontWeight: 700,
                      color: activeProfile.strictness_score >= 70 ? "#FF6B6B" :
                             activeProfile.strictness_score >= 40 ? "#F59E0B" : "#00C853" }}>
                      Strictness: {activeProfile.strictness_score}/100
                    </span>
                    <span style={{ fontSize: 11, color: "#6b7280", marginLeft: 8 }}>
                      {activeProfile.strictness_score >= 80 ? "Ruthless" :
                       activeProfile.strictness_score >= 60 ? "Demanding" :
                       activeProfile.strictness_score >= 40 ? "Balanced" : "Lenient"}
                    </span>
                    {activeProfile.avg_exam_grade && (
                      <span style={{ fontSize: 10, color: "#3a3a50", marginLeft: 8 }}>
                        (avg grade: {activeProfile.avg_exam_grade}/30)
                      </span>
                    )}
                  </div>
                )}
              </div>
            )}
          </Card>

          {/* Right: Radar Chart */}
          <Card>
            <label style={labelStyle}>Teaching Style Radar</label>
            {activeProfile.radar ? (
              <RadarChart radar={activeProfile.radar} />
            ) : (
              <div style={{ height: 400, display: "flex", alignItems: "center", justifyContent: "center",
                color: "#2a2a40", fontSize: 14, flexDirection: "column", gap: 8 }}>
                <span style={{ fontSize: 48 }}>📊</span>
                Upload recordings and run analysis to see your radar chart
              </div>
            )}
          </Card>
        </div>
      ) : (
        /* ── CHAT PHASE ─────────────────────────────────────────────── */
        <Card>
          <label style={labelStyle}>💬 Ask "{activeProfile.name}"</label>

          {/* Mode selector + New Chat */}
          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 6 }}>
            <span style={{ fontSize: 11, color: "#6b7280", textTransform: "uppercase", letterSpacing: "0.08em", fontWeight: 700 }}>Mode</span>
            <motion.button whileHover={{ scale: 1.04 }} onClick={clearChat}
              style={{ background: "none", border: "1px solid #1e1e32", borderRadius: 7,
                padding: "3px 12px", color: "#6b7280", cursor: "pointer", fontSize: 11, fontWeight: 600 }}>
              ↺ New Chat
            </motion.button>
          </div>
          <div style={{ display: "flex", gap: 6, marginBottom: 12 }}>
            {[
              { id: "freeform", label: "💬 Freeform", desc: "Ask anything" },
              { id: "oral_exam", label: "📝 Oral Exam", desc: "Get graded /30" },
              { id: "explain_topic", label: "🎓 Explain Topic", desc: "In their words" },
            ].map(m => (
              <motion.button key={m.id} whileHover={{ scale: 1.02 }}
                onClick={() => setChatMode(m.id)}
                style={{ ...btnStyle, flex: 1, textAlign: "center",
                  background: chatMode === m.id ? "#6C63FF20" : "#0d0d18",
                  border: `1px solid ${chatMode === m.id ? "#6C63FF" : "#1e1e32"}`,
                  color: chatMode === m.id ? "#6C63FF" : "#6b7280" }}>
                <div style={{ fontWeight: 700, fontSize: 11 }}>{m.label}</div>
                <div style={{ fontSize: 9, marginTop: 2 }}>{m.desc}</div>
              </motion.button>
            ))}
          </div>

          {/* Topic input for oral exam and explain topic */}
          {(chatMode === "oral_exam" || chatMode === "explain_topic") && (
            <input value={chatTopic} onChange={e => setChatTopic(e.target.value)}
              placeholder={chatMode === "oral_exam"
                ? "Exam topic (e.g. Thermodynamics — Chapter 5)"
                : "Topic to explain (e.g. Fourier transforms)"}
              style={{ ...inputStyle, marginBottom: 12, fontSize: 11 }} />
          )}

          {/* Mode description */}
          <p style={{ fontSize: 11, color: "#6b7280", marginBottom: 12 }}>
            {chatMode === "freeform" && "Ask any question — AI answers exactly as this person would."}
            {chatMode === "oral_exam" && "The persona will examine you with questions, give feedback, and grade you out of 30 at the end. Say \"grade me\" when ready."}
            {chatMode === "explain_topic" && "Ask about a topic and hear how this person would explain it in their own words and style."}
          </p>

          {/* Restricted Memory toggle */}
          <div style={{
            background: restrictedMemory ? "rgba(255,107,107,0.08)" : "#0d0d1880",
            border: `1px solid ${restrictedMemory ? "#FF6B6B" : "#1e1e32"}`,
            borderRadius: 8, padding: "8px 12px", marginBottom: 12,
            display: "flex", alignItems: "center", gap: 10, transition: "all 0.2s",
          }}>
            <label style={{ display: "flex", alignItems: "center", gap: 6, fontSize: 11,
              color: restrictedMemory ? "#FF6B6B" : "#9ca3af", cursor: "pointer", flex: 1 }}>
              <input type="checkbox" checked={restrictedMemory}
                onChange={e => setRestrictedMemory(e.target.checked)}
                style={{ accentColor: "#FF6B6B" }} />
              🔒 Restricted Memory
            </label>
            <span style={{ fontSize: 10, color: restrictedMemory ? "#FF6B6B" : "#3a3a50" }}>
              {restrictedMemory
                ? "Clone can ONLY discuss uploaded material"
                : "Clone uses full knowledge"}
            </span>
          </div>

          {/* Avatar controls */}
          <div style={{ background: "#0d0d1880", border: "1px solid #1e1e32", borderRadius: 8,
            padding: 10, marginBottom: 12, display: "flex", alignItems: "center", gap: 12, flexWrap: "wrap" }}>
            <label style={{ display: "flex", alignItems: "center", gap: 6, fontSize: 11, color: "#9ca3af", cursor: "pointer" }}>
              <input type="checkbox" checked={avatarEnabled} onChange={e => setAvatarEnabled(e.target.checked)}
                style={{ accentColor: "#6C63FF" }} />
              🎬 Talking avatar
            </label>
            {avatarEnabled && (
              <>
                <select value={avatarTier} onChange={e => setAvatarTier(e.target.value)}
                  style={{ ...selectStyle, fontSize: 10, padding: "4px 8px" }}>
                  <optgroup label="🎤 Fish Audio (Cloned Voice)">
                    <option value="premium">🎤 Cloned voice (Fish, closest match)</option>
                    <option value="fish_default">🎤 Fish API default clone</option>
                    <option value="fish_reference">🎤 Live reference clips (identity test)</option>
                    <option value="fish_humanized">🎤✨ Humanized clone (experimental)</option>
                  </optgroup>
                  <optgroup label="Other providers">
                    <option value="budget">Budget — generic voice (OpenAI)</option>
                    <option value="elevenlabs_cloned">🎭 Expressive cloned (ElevenLabs)</option>
                    <option value="elevenlabs_v3">ElevenLabs v3 via KIE (legacy)</option>
                    <option value="hume">🧠 Hume Octave</option>
                  </optgroup>
                </select>
                {/* Voice style selector */}
                {(avatarTier === "elevenlabs_v3" || avatarTier === "hume" || avatarTier === "fish_humanized") && (
                  <div style={{ display: "flex", gap: 4, alignItems: "center" }}>
                    <span style={{ fontSize: 10, color: "#6b7280", whiteSpace: "nowrap" }}>Style:</span>
                    {["native", "professor", "friendly", "lazy"].map(s => (
                      <motion.button key={s} whileHover={{ scale: 1.04 }}
                        onClick={() => setVoiceStyle(s)}
                        style={{
                          background: voiceStyle === s ? "rgba(108,99,255,0.2)" : "none",
                          border: `1px solid ${voiceStyle === s ? "#6C63FF" : "#1e1e32"}`,
                          borderRadius: 6, padding: "2px 8px", cursor: "pointer",
                          fontSize: 10, color: voiceStyle === s ? "#6C63FF" : "#6b7280",
                          fontWeight: voiceStyle === s ? 700 : 400,
                        }}>
                        {s === "native" ? "🧬 Native" : s === "professor" ? "🎓 Prof" : s === "friendly" ? "😊 Friendly" : "😴 Lazy"}
                      </motion.button>
                    ))}
                  </div>
                )}

                {!activeProfile.photo_b64 ? (
                  <label style={{ ...btnStyle, fontSize: 10, padding: "3px 8px", cursor: "pointer", color: "#F59E0B", borderColor: "#F59E0B" }}>
                    📷 Upload photo
                    <input type="file" accept="image/*,.jpg,.jpeg,.png,.webp" hidden
                      onChange={e => e.target.files[0] && uploadPhoto(e.target.files[0])} />
                  </label>
                ) : (
                  <span style={{ fontSize: 10, color: "#00C853" }}>📷 Photo set</span>
                )}
                {(avatarTier === "premium" || avatarTier === "fish_humanized") && !activeProfile.fish_voice_id && (
                  <motion.button whileHover={{ scale: 1.02 }} onClick={() => cloneVoice(false, "accent")}
                    style={{ ...btnStyle, fontSize: 10, padding: "3px 8px", color: "#F59E0B", borderColor: "#F59E0B" }}>
                    🎤 Clone voice (Fish)
                  </motion.button>
                )}
                {avatarTier === "fish_default" && !activeProfile.fish_default_voice_id && (
                  <motion.button whileHover={{ scale: 1.02 }} onClick={() => cloneVoice(false, "default")}
                    style={{ ...btnStyle, fontSize: 10, padding: "3px 8px", color: "#F59E0B", borderColor: "#F59E0B" }}>
                    🎤 Clone default Fish
                  </motion.button>
                )}
                {avatarTier === "elevenlabs_cloned" && !activeProfile.elevenlabs_voice_id && (
                  <motion.button whileHover={{ scale: 1.02 }} onClick={cloneVoiceElevenLabs}
                    style={{ ...btnStyle, fontSize: 10, padding: "3px 8px", color: "#6C63FF", borderColor: "#6C63FF" }}>
                    🎭 Clone voice (ElevenLabs)
                  </motion.button>
                )}
                {activeProfile.fish_voice_id && (avatarTier === "premium" || avatarTier === "fish_humanized") && (
                  <>
                    <span style={{ fontSize: 10, color: "#00C853" }}>
                      {avatarTier === "fish_humanized" ? "🎤✨ Fish humanized active" : "🎤 Fish clone active"}
                    </span>
                    <motion.button whileHover={{ scale: 1.02 }} onClick={() => cloneVoice(true, "accent")}
                      style={{ ...btnStyle, fontSize: 10, padding: "3px 8px", color: "#9ca3af", borderColor: "#374151" }}>
                      ↻ Re-clone
                    </motion.button>
                  </>
                )}
                {activeProfile.fish_default_voice_id && avatarTier === "fish_default" && (
                  <>
                    <span style={{ fontSize: 10, color: "#00C853" }}>🎤 Fish default active</span>
                    <motion.button whileHover={{ scale: 1.02 }} onClick={() => cloneVoice(true, "default")}
                      style={{ ...btnStyle, fontSize: 10, padding: "3px 8px", color: "#9ca3af", borderColor: "#374151" }}>
                      ↻ Re-clone default
                    </motion.button>
                  </>
                )}
                {avatarTier === "fish_reference" && (
                  <span style={{ fontSize: 10, color: "#00C853" }}>🎤 Uses uploaded clips directly</span>
                )}
                {(activeProfile.total_minutes || 0) < 3 && avatarTier !== "budget" && (
                  <span style={{ fontSize: 10, color: "#F59E0B" }}>
                    Low identity data: {(activeProfile.total_minutes || 0).toFixed(1)} min
                  </span>
                )}
                {activeProfile.elevenlabs_voice_id && avatarTier === "elevenlabs_cloned" && (
                  <span style={{ fontSize: 10, color: "#00C853" }}>🎭 ElevenLabs clone active</span>
                )}
              </>
            )}
          </div>

          {/* Chat messages */}
          <div style={{ maxHeight: 400, overflowY: "auto", marginBottom: 16, display: "flex",
            flexDirection: "column", gap: 8 }}>
            {chatMessages.length === 0 && (
              <div style={{ color: "#3a3a50", fontSize: 12, textAlign: "center", padding: 40 }}>
                {chatMode === "oral_exam"
                  ? `Say "start" to begin the oral exam`
                  : chatMode === "explain_topic"
                    ? `Enter a topic above and ask "${activeProfile.name}" to explain it`
                    : restrictedMemory
                      ? `Ask about topics from uploaded material — "${activeProfile.name}" will only discuss what was taught`
                      : `Ask a question to hear how "${activeProfile.name}" would answer`}
              </div>
            )}
            {chatMessages.map((msg, i) => (
              <div key={i} style={{
                alignSelf: msg.role === "user" ? "flex-end" : "flex-start",
                maxWidth: "80%",
                background: msg.role === "user" ? "#6C63FF20" : msg.role === "error" ? "#FF6B6B20" : "#0d0d18",
                border: `1px solid ${msg.role === "user" ? "#6C63FF40" : msg.role === "error" ? "#FF6B6B40" : "#1e1e32"}`,
                borderRadius: 10, padding: "10px 14px",
              }}>
                <div style={{ fontSize: 10, color: "#6b7280", marginBottom: 4, fontWeight: 700 }}>
                  {msg.role === "user" ? "You" : msg.role === "error" ? "Error" : `🪞 ${activeProfile.name}`}
                </div>
                <div style={{ fontSize: 13, color: "#e8e8f0", whiteSpace: "pre-wrap" }}>{msg.text}</div>

                {/* Talking avatar video / audio */}
                {msg.role === "persona" && (msg.video_b64 || msg.audio_b64) && (
                  <div style={{ marginTop: 8 }}>
                    {msg.video_b64 ? (
                      <video controls autoPlay style={{ width: "100%", maxWidth: 300, borderRadius: 8 }}
                        src={`data:video/mp4;base64,${msg.video_b64}`} />
                    ) : (
                      <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                        {activeProfile.photo_b64 && (
                          <img src={`data:image/jpeg;base64,${activeProfile.photo_b64}`}
                            style={{ width: 48, height: 48, borderRadius: "50%", objectFit: "cover" }} alt="" />
                        )}
                        <audio controls src={`data:audio/mpeg;base64,${msg.audio_b64}`}
                          style={{ flex: 1, height: 32 }} />
                      </div>
                    )}
                  </div>
                )}

                {/* Grade badge for oral exams */}
                {msg.grade != null && (
                  <div style={{ display: "inline-flex", alignItems: "center", gap: 8, marginTop: 8,
                    background: msg.grade >= 18 ? "#00C85320" : "#FF6B6B20",
                    border: `1px solid ${msg.grade >= 18 ? "#00C853" : "#FF6B6B"}`,
                    borderRadius: 8, padding: "6px 12px" }}>
                    <span style={{ fontSize: 20, fontWeight: 800,
                      color: msg.grade >= 18 ? "#00C853" : "#FF6B6B" }}>
                      {msg.grade}/30
                    </span>
                    <span style={{ fontSize: 11, color: "#9ca3af" }}>
                      {msg.grade >= 28 ? "Excellent" : msg.grade >= 24 ? "Very good" :
                       msg.grade >= 18 ? "Passed" : "Not sufficient"}
                    </span>
                  </div>
                )}

                {/* Feedback buttons */}
                {msg.role === "persona" && !msg.feedback && (
                  <div style={{ display: "flex", gap: 8, marginTop: 8 }}>
                    <motion.button whileHover={{ scale: 1.1 }}
                      onClick={() => sendFeedback(msg, "positive")}
                      style={{ background: "none", border: "1px solid #1e1e32", borderRadius: 6,
                        padding: "2px 8px", fontSize: 11, cursor: "pointer", color: "#00C853" }}>
                      👍 Sounds like me
                    </motion.button>
                    <motion.button whileHover={{ scale: 1.1 }}
                      onClick={() => sendFeedback(msg, "negative")}
                      style={{ background: "none", border: "1px solid #1e1e32", borderRadius: 6,
                        padding: "2px 8px", fontSize: 11, cursor: "pointer", color: "#FF6B6B" }}>
                      👎 Not how I'd say it
                    </motion.button>
                  </div>
                )}
                {msg.feedback && (
                  <div style={{ fontSize: 10, color: msg.feedback === "positive" ? "#00C853" : "#FF6B6B",
                    marginTop: 4 }}>
                    {msg.feedback === "positive" ? "✓ Marked as accurate" : "✗ Marked for correction"}
                  </div>
                )}
              </div>
            ))}
            {chatLoading && (
              <div style={{ fontSize: 12, color: "#6C63FF", padding: 8 }}>
                🪞 {chatMode === "oral_exam" ? "Preparing next question..." :
                     chatMode === "explain_topic" ? "Formulating explanation..." :
                     restrictedMemory ? "Searching uploaded material only..." :
                     "Thinking as you would..."}
              </div>
            )}
          </div>

          {/* Chat input */}
          <div style={{ display: "flex", gap: 8 }}>
            <input value={chatInput}
              onChange={e => setChatInput(e.target.value)}
              onKeyDown={e => e.key === "Enter" && !e.shiftKey && sendChat()}
              placeholder={chatMode === "oral_exam" ? 'Type "start" to begin, or answer the question...'
                : chatMode === "explain_topic" ? "What topic should they explain?"
                : "Ask a question..."}
              style={{ ...inputStyle, flex: 1 }} />
            <motion.button whileHover={{ scale: 1.02 }} onClick={sendChat}
              disabled={chatLoading || !chatInput.trim()}
              style={{ ...btnStyle, background: "#6C63FF", color: "#fff", whiteSpace: "nowrap" }}>
              Send (1 cr)
            </motion.button>
          </div>

          {(activeProfile.feedback_positive > 0 || activeProfile.feedback_negative > 0) && (
            <div style={{ fontSize: 10, color: "#3a3a50", marginTop: 8, textAlign: "center" }}>
              Feedback: {activeProfile.feedback_positive || 0} 👍 · {activeProfile.feedback_negative || 0} 👎 — more feedback = better accuracy
            </div>
          )}
        </Card>
      )}
    </div>
  );
}

// ── Tabs ──────────────────────────────────────────────────────────────────────
const TABS = [
{ id: "diagram",    label: "Generate Diagrams", icon: "⬡" },
{ id: "refine",     label: "Refine Image",      icon: "✦" },
{ id: "image",      label: "Generate Image",    icon: "🖼" },
{ id: "video",      label: "Generate Video",    icon: "▶" },
{ id: "music",      label: "Generate Music",    icon: "♪" },
{ id: "plans",      label: "Plans",             icon: "◈" },
{ id: "book",       label: "Book to Movie",     icon: "⬡" },
{ id: "manga",      label: "Book to Visual",    icon: "📖" },   // manga | manhwa | comic | children's
{ id: "mirror",     label: "Voice Mirror",      icon: "🪞" },
{ id: "virtualenv", label: "Virtual Env",       icon: "🌐" },
];

// ── DiagramTab v2 — multi-panel textbook figure generator ──────────────────

const DIAGRAM_TIERS = [
  {
    key: "standard", label: "Standard", credits: 8,
    detail: "Full-canvas diagram",
    note: "medium quality · ~40 s",
    color: "#00C853",
  },
  {
    key: "premium", label: "Premium", credits: 16,
    detail: "Full-canvas diagram",
    note: "high quality · ~60 s",
    color: "#6C63FF",
    default: true,
  },
  {
    key: "ultra", label: "Ultra", credits: 28,
    detail: "2 candidates generated, best returned",
    note: "high quality · ~90 s",
    color: "#FF6B6B",
  },
];

const DIAGRAM_STYLES = [
  { key: "academic",    label: "Academic",    icon: "📚", desc: "NeurIPS / Nature publication style" },
  { key: "engineering", label: "Engineering", icon: "⚙️", desc: "Technical plate, annotated, dimensioned" },
  { key: "medical",     label: "Medical",     icon: "🧬", desc: "Anatomy atlas, clinical, color-coded layers" },
  { key: "product",     label: "Product",     icon: "📦", desc: "Teardown / exploded view, Apple-style" },
];

const DIAGRAM_EXAMPLES = [
  { label: "Jet engine",      text: "Cross-section of a high-bypass turbofan jet engine, showing fan, compressor stages, combustion chamber, turbines, and exhaust nozzle with airflow path." },
  { label: "Transformer arch", text: "Transformer encoder-decoder architecture with multi-head attention, showing token embeddings, positional encoding, attention heads, feed-forward layers, and residual connections." },
  { label: "Li-ion battery",  text: "Exploded view of a cylindrical lithium-ion battery cell showing anode, cathode, porous separator, electrolyte, current collectors, and ion flow paths during charge." },
  { label: "Human heart",     text: "Detailed cross-section of the human heart showing all four chambers, valves, coronary arteries, chordae tendineae, and blood flow directions." },
  { label: "MEMS sensor",     text: "Exploded view of a MEMS piezoresistive pressure sensor: silicon diaphragm, piezoresistors, aluminum metal contacts, glass substrate, and anodic bonding layer." },
  { label: "Attention head",  text: "Close-up diagram of a single scaled dot-product attention head showing query, key, value matrices, softmax operation, and output projection." },
];

function DiagramProgressBar({ progress, statusMsg }) {
  const stages = [
    { pct: 8,   label: "Analysing" },
    { pct: 22,  label: "Planning" },
    { pct: 30,  label: "Generating" },
    { pct: 80,  label: "Composing" },
    { pct: 100, label: "Complete" },
  ];
  const cur = stages.reduce((b, s) => (progress >= s.pct ? s : b), stages[0]);
  return (
    <div style={{ marginBottom: 16 }}>
      <div style={{ display: "flex", justifyContent: "space-between", marginBottom: 6 }}>
        <span style={{ fontSize: 11, color: "#9ca3af" }}>{statusMsg || cur.label}</span>
        <span style={{ fontSize: 11, color: "#6C63FF", fontWeight: 700 }}>{progress}%</span>
      </div>
      <div style={{ height: 5, background: "#1e1e32", borderRadius: 3, overflow: "hidden" }}>
        <motion.div
          animate={{ width: `${progress}%` }}
          transition={{ duration: 0.6, ease: "easeOut" }}
          style={{ height: "100%", borderRadius: 3, background: "linear-gradient(90deg, #6C63FF, #00E5FF)" }}
        />
      </div>
      <div style={{ display: "flex", justifyContent: "space-between", marginTop: 10 }}>
        {stages.map(s => {
          const done   = progress >= s.pct;
          const active = cur.pct === s.pct && progress < 100;
          return (
            <div key={s.pct} style={{ display: "flex", flexDirection: "column", alignItems: "center", gap: 4, flex: 1 }}>
              <div style={{
                width: 9, height: 9, borderRadius: "50%",
                background: done ? "linear-gradient(135deg,#6C63FF,#00E5FF)" : "#1e1e32",
                border: active ? "2px solid #6C63FF" : "2px solid #2a2a40",
                transition: "all 0.3s",
              }} />
              <span style={{
                fontSize: 9, color: done ? "#6b7280" : "#3a3a50",
                textTransform: "uppercase", letterSpacing: "0.06em", textAlign: "center",
              }}>{s.label}</span>
            </div>
          );
        })}
      </div>
    </div>
  );
}

function PlanSummary({ plan }) {
  const [open, setOpen] = useState(false);
  if (!plan) return null;
  return (
    <div style={{ marginTop: 14 }}>
      <button onClick={() => setOpen(v => !v)}
        style={{ background: "none", border: "none", color: "#6b7280",
          fontSize: 11, cursor: "pointer", padding: 0 }}>
        {open ? "▲" : "▼"} Figure plan
      </button>
      <AnimatePresence>
        {open && (
          <motion.div
            initial={{ height: 0, opacity: 0 }} animate={{ height: "auto", opacity: 1 }}
            exit={{ height: 0, opacity: 0 }} style={{ overflow: "hidden" }}>
            <div style={{ marginTop: 8, padding: 14, background: "#0d0d18",
              borderRadius: 10, border: "1px solid #1e1e32", fontSize: 11 }}>
              <div style={{ color: "#00E5FF", fontWeight: 700, marginBottom: 8 }}>{plan.title}</div>
              <div style={{ marginBottom: 6 }}>
                <span style={{ color: "#6b7280", textTransform: "uppercase", letterSpacing: "0.08em" }}>A · </span>
                <span style={{ color: "#9ca3af" }}>{plan.central?.subject}</span>
              </div>
              {plan.panels?.map((p, i) => (
                <div key={i} style={{ marginBottom: 3 }}>
                  <span style={{ color: "#6b7280", textTransform: "uppercase", letterSpacing: "0.08em" }}>{p.label} · </span>
                  <span style={{ color: "#9ca3af" }}>{p.title}</span>
                  <span style={{ color: "#3a3a50", marginLeft: 6 }}>— {p.focus}</span>
                </div>
              ))}
            </div>
          </motion.div>
        )}
      </AnimatePresence>
    </div>
  );
}

function DiagramTab({ plan: userPlan, credits, onUseCredit }) {
  const [description, setDescription] = useState("");
  const [tier,   setTier]   = useState("premium");
  const [style,  setStyle]  = useState("academic");
  const [jobId,  setJobId]  = useState(null);
  const [loading, setLoading] = useState(false);
  const [progress, setProgress] = useState(0);
  const [statusMsg, setStatusMsg] = useState("");
  const [result,  setResult]  = useState(null);
  const [error,   setError]   = useState(null);

  usePollJob(
    jobId,
    (results, err) => {
      setLoading(false); setJobId(null);
      if (err) { setError(err); return; }
      setResult(results);
    },
    (pct, partial) => {
      setProgress(pct);
      if (partial?.status_msg) setStatusMsg(partial.status_msg);
    },
  );

  const selTier  = DIAGRAM_TIERS.find(t => t.key === tier) || DIAGRAM_TIERS[1];
  const selStyle = DIAGRAM_STYLES.find(s => s.key === style) || DIAGRAM_STYLES[0];

  const generate = async () => {
    if (!description.trim()) return;
    if (!onUseCredit("diagram_v2", selTier.credits)) return;
    setLoading(true); setError(null); setResult(null);
    setProgress(0); setStatusMsg("");
    try {
      const { data } = await axios.post(`${API}/api/diagram/v2/generate`, {
        description, tier, style,
      });
      setJobId(data.job_id);
    } catch (e) {
      setError(e?.response?.data?.detail || e.message || "Generation failed");
      setLoading(false);
    }
  };

  const download = () => {
    if (!result?.image_b64) return;
    const a = document.createElement("a");
    a.href = `data:image/jpeg;base64,${result.image_b64}`;
    a.download = `pyxeloracle_figure_${Date.now()}.jpg`;
    a.click();
  };

  return (
    <div style={{ maxWidth: 1140 }}>

      {/* Header */}
      <div style={{ marginBottom: 22 }}>
        <h2 style={{
          fontSize: 22, fontWeight: 800, margin: "0 0 6px",
          background: "linear-gradient(135deg,#6C63FF,#00E5FF)",
          WebkitBackgroundClip: "text", WebkitTextFillColor: "transparent",
        }}>Figure Generator</h2>
        <p style={{ fontSize: 13, color: "#6b7280", margin: 0 }}>
          Describe what you want — the AI writes a full pixel-level visual specification
          (zones, shapes, colors, arrows, callouts) then generates one large, coherent
          diagram. No stitching. NeurIPS-quality output.
        </p>
      </div>

      <div style={{ display: "grid", gridTemplateColumns: "360px 1fr", gap: 20 }}>

        {/* ── LEFT: Controls ── */}
        <div style={{ display: "flex", flexDirection: "column", gap: 14 }}>

          {/* Description */}
          <Card>
            <label style={labelStyle}>Describe your figure</label>
            <textarea
              value={description}
              onChange={e => setDescription(e.target.value)}
              placeholder={"What do you want to visualize?\n\nExamples:\n• Exploded view of a turbojet engine\n• Cross-section of a lithium-ion cell\n• Transformer attention mechanism\n• Human cochlea anatomy"}
              style={{ ...inputStyle, height: 160, resize: "vertical" }}
            />
            <div style={{ display: "flex", flexWrap: "wrap", gap: 5, marginTop: 10 }}>
              {DIAGRAM_EXAMPLES.map(ex => (
                <motion.button key={ex.label} whileHover={{ scale: 1.03 }}
                  onClick={() => setDescription(ex.text)}
                  style={{ ...btnStyle, padding: "3px 9px", fontSize: 11 }}>
                  {ex.label}
                </motion.button>
              ))}
            </div>
          </Card>

          {/* Style */}
          <Card>
            <label style={labelStyle}>Style</label>
            <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 8 }}>
              {DIAGRAM_STYLES.map(s => {
                const active = style === s.key;
                return (
                  <motion.button key={s.key} whileHover={{ scale: 1.02 }} whileTap={{ scale: 0.98 }}
                    onClick={() => setStyle(s.key)}
                    style={{
                      background: active ? "rgba(108,99,255,0.12)" : "#0d0d18",
                      border: `1px solid ${active ? "#6C63FF" : "#1e1e32"}`,
                      borderRadius: 10, padding: "8px 10px", cursor: "pointer", textAlign: "left",
                    }}>
                    <div style={{ display: "flex", alignItems: "center", gap: 6, marginBottom: 2 }}>
                      <span style={{ fontSize: 16 }}>{s.icon}</span>
                      <span style={{ fontSize: 12, fontWeight: 700, color: active ? "#e8e8f0" : "#9ca3af" }}>
                        {s.label}
                      </span>
                    </div>
                    <div style={{ fontSize: 10, color: "#4a4a6a", lineHeight: 1.4 }}>{s.desc}</div>
                  </motion.button>
                );
              })}
            </div>
          </Card>

          {/* Quality tier */}
          <Card>
            <label style={labelStyle}>Quality tier</label>
            <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
              {DIAGRAM_TIERS.map(t => {
                const active = tier === t.key;
                return (
                  <motion.button key={t.key} whileHover={{ scale: 1.01 }}
                    onClick={() => setTier(t.key)}
                    style={{
                      background: active ? `${t.color}12` : "#0d0d18",
                      border: `1px solid ${active ? t.color : "#1e1e32"}`,
                      borderRadius: 10, padding: "10px 14px", cursor: "pointer", textAlign: "left",
                      display: "flex", justifyContent: "space-between", alignItems: "center",
                    }}>
                    <div>
                      <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                        <span style={{ fontSize: 13, fontWeight: 700, color: active ? t.color : "#e8e8f0" }}>
                          {t.label}
                        </span>
                        {t.default && <span style={{ fontSize: 9, color: "#6b7280",
                          textTransform: "uppercase", background: "#1e1e32",
                          borderRadius: 4, padding: "1px 5px" }}>recommended</span>}
                      </div>
                      <div style={{ fontSize: 11, color: "#6b7280", marginTop: 2 }}>{t.detail}</div>
                      <div style={{ fontSize: 10, color: "#3a3a50", marginTop: 1 }}>{t.note}</div>
                    </div>
                    <span style={{ fontSize: 13, color: t.color, fontWeight: 700, flexShrink: 0, marginLeft: 10 }}>
                      ⚡ {t.credits} cr
                    </span>
                  </motion.button>
                );
              })}
            </div>
          </Card>

          {/* Generate */}
          <Card>
            <CreditCostPreview
              credits={selTier.credits}
              label={`${selStyle.icon} ${selStyle.label} · ${selTier.detail}`}
            />
            <PrimaryButton
              onClick={generate} loading={loading}
              disabled={!description.trim() || loading}
              style={{ width: "100%", justifyContent: "center" }}>
              🔬 Generate Figure — {selTier.credits} credits
            </PrimaryButton>
            {error && (
              <div style={{ marginTop: 10, padding: "10px 12px",
                background: "rgba(255,107,107,0.08)", border: "1px solid rgba(255,107,107,0.3)",
                borderRadius: 8, fontSize: 11, color: "#FF6B6B" }}>
                {error}
              </div>
            )}
          </Card>
        </div>

        {/* ── RIGHT: Result ── */}
        <Card style={{ minHeight: 480 }}>

          {/* Loading state */}
          {loading && (
            <div style={{ padding: "4px 0" }}>
              <div style={{ fontSize: 13, fontWeight: 700, color: "#e8e8f0",
                marginBottom: 16, display: "flex", alignItems: "center", gap: 8 }}>
                <Spinner size={16} /> Generating your figure…
              </div>
              <DiagramProgressBar progress={progress} statusMsg={statusMsg} />
              <div style={{ fontSize: 11, color: "#3a3a50", lineHeight: 1.6, marginTop: 12 }}>
                GPT-4o is planning the figure structure, then generating each
                panel simultaneously via gpt-image-1. This typically takes
                {tier === "standard" ? " 30–50" : tier === "premium" ? " 50–75" : " 70–100"} seconds.
              </div>
            </div>
          )}

          {/* Result */}
          {result && !loading && (
            <div>
              <div style={{ borderRadius: 10, overflow: "hidden",
                border: "1px solid #1e1e32", marginBottom: 14 }}>
                <img
                  src={`data:image/jpeg;base64,${result.image_b64}`}
                  alt="Generated figure"
                  style={{ width: "100%", display: "block" }}
                />
              </div>
              <div style={{ display: "flex", gap: 10, marginBottom: 8 }}>
                <motion.button
                  whileHover={{ scale: 1.02, borderColor: "#6C63FF" }}
                  onClick={download}
                  style={{ flex: 1, background: "rgba(108,99,255,0.08)",
                    border: "1px solid rgba(108,99,255,0.3)", borderRadius: 9,
                    padding: "9px 14px", color: "#6C63FF", fontSize: 12,
                    cursor: "pointer", fontWeight: 600 }}>
                  ⬇ Download Figure (JPEG)
                </motion.button>
                <motion.button
                  whileHover={{ scale: 1.02 }}
                  onClick={() => { setResult(null); setProgress(0); setStatusMsg(""); }}
                  style={{ background: "#0d0d18", border: "1px solid #1e1e32",
                    borderRadius: 9, padding: "9px 14px", color: "#6b7280",
                    fontSize: 12, cursor: "pointer" }}>
                  ↺ New
                </motion.button>
              </div>
              <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
                {result.panel_count && (
                  <span style={{ fontSize: 11, color: "#6b7280", background: "#0d0d18",
                    border: "1px solid #1e1e32", borderRadius: 6, padding: "2px 8px" }}>
                    {result.panel_count} panels
                  </span>
                )}
                {result.cost_usd && (
                  <span style={{ fontSize: 11, color: "#6b7280", background: "#0d0d18",
                    border: "1px solid #1e1e32", borderRadius: 6, padding: "2px 8px" }}>
                    ~${result.cost_usd} API cost
                  </span>
                )}
                <span style={{ fontSize: 11, color: "#6b7280", background: "#0d0d18",
                  border: "1px solid #1e1e32", borderRadius: 6, padding: "2px 8px" }}>
                  gpt-image-1
                </span>
              </div>
              <PlanSummary plan={result.plan} />
            </div>
          )}

          {/* Empty state */}
          {!result && !loading && (
            <div style={{ height: 420, display: "flex", flexDirection: "column",
              alignItems: "center", justifyContent: "center", gap: 14, color: "#2a2a40" }}>
              <div style={{ fontSize: 52 }}>🔬</div>
              <div style={{ fontSize: 13, textAlign: "center", lineHeight: 1.7 }}>
                Describe what you want to visualize.<br />
                <span style={{ color: "#3a3a50" }}>
                  The AI plans a central exploded view + labeled detail panels,<br />
                  generates each separately, then composes a textbook-style figure.
                </span>
              </div>
            </div>
          )}

        </Card>
      </div>
    </div>
  );
}

function RefineTab({ onUseCredit }) {
  const [image, setImage] = useState(null);
  const [imageB64, setImageB64] = useState("");
  const [prompt, setPrompt] = useState("");
  const [aspectRatio, setAspectRatio] = useState("16:9");
  const [resolution, setResolution] = useState("2K");
  const [loading, setLoading] = useState(false);
  const [result, setResult] = useState(null);

  const handleFile = (e) => {
    const file = e.target.files[0];
    if (!file) return;
    const reader = new FileReader();
    reader.onload = ev => {
      const b64 = ev.target.result.split(",")[1];
      setImageB64(b64);
      setImage(ev.target.result);
    };
    reader.readAsDataURL(file);
  };

  const refine = async () => {
    if (!imageB64 || !prompt) return;
    const refineCost = resolution === "4K" ? 25 : 15;
    if (!onUseCredit("refine", refineCost)) return;
    setLoading(true);
    try {
      const { data } = await axios.post(`${API}/api/image/refine`, {
        image_b64: imageB64, edit_prompt: prompt,
        aspect_ratio: aspectRatio, resolution,
      });
      if (data.success) setResult(`data:image/png;base64,${data.image_b64}`);
    } finally {
      setLoading(false);
    }
  };

  return (
    <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 20 }}>
      <Card>
        <label style={labelStyle}>Upload Image</label>
        <input type="file" accept="image/*" onChange={handleFile}
          style={{ display: "block", marginBottom: 12, color: "#9ca3af", fontSize: 13 }} />
        {image && <img src={image} alt="source" style={{ width: "100%", borderRadius: 8, marginBottom: 12 }} />}
        <label style={labelStyle}>Edit Instructions</label>
        <textarea value={prompt} onChange={e => setPrompt(e.target.value)}
          placeholder="Describe what to change..."
          style={{ ...inputStyle, height: 100 }} />
        <div style={{ display: "flex", gap: 12, marginTop: 12, marginBottom: 4 }}>
          <div style={{ flex: 1 }}>
            <label style={labelStyle}>Aspect Ratio</label>
            <select value={aspectRatio} onChange={e => setAspectRatio(e.target.value)} style={selectStyle}>
              <option value="16:9">16:9 — Landscape</option>
              <option value="1:1">1:1 — Square</option>
              <option value="3:2">3:2 — Photo</option>
              <option value="21:9">21:9 — Ultrawide</option>
              <option value="9:16">9:16 — Portrait</option>
            </select>
          </div>
          <div style={{ flex: 1 }}>
            <label style={labelStyle}>Resolution</label>
            <select value={resolution} onChange={e => setResolution(e.target.value)} style={selectStyle}>
              <option value="2K">2K — Standard</option>
              <option value="4K">4K — High res</option>
            </select>
          </div>
        </div>
        <div style={{ marginTop: 12 }}>
          <CreditCostPreview credits={resolution === "4K" ? 25 : 15} label={`${resolution} refinement`} />
          <PrimaryButton onClick={refine} loading={loading} disabled={!image || !prompt} style={{ width: "100%" }}>
            ✦ Refine Image — {resolution === "4K" ? 25 : 15} credits
          </PrimaryButton>
        </div>
      </Card>
      <Card>
        {result ? (
          <>
            <img src={result} alt="refined" style={{ width: "100%", borderRadius: 8, marginBottom: 12 }} />
            <motion.button
              whileHover={{ scale: 1.02 }}
              onClick={() => { const a = document.createElement("a"); a.href = result; a.download = "refined.png"; a.click(); }}
              style={{ ...btnStyle, width: "100%" }}
            >
              ⬇ Download
            </motion.button>
          </>
        ) : (
          <div style={{ height: 300, display: "flex", alignItems: "center", justifyContent: "center", color: "#2a2a40", fontSize: 48 }}>✦</div>
        )}
      </Card>
    </div>
  );
}

function VideoTab({ plan, onUseCredit }) {
  const [prompt, setPrompt] = useState("");
  const [duration, setDuration] = useState(10);
  const [quality, setQuality] = useState("standard");
  const [size, setSize] = useState("1280x720");
  const [jobId, setJobId] = useState(null);
  const [loading, setLoading] = useState(false);
  const [progress, setProgress] = useState(0);
  const [videoB64, setVideoB64] = useState(null);
  const [enhancedPrompt, setEnhancedPrompt] = useState("");

  const creditCost = getVideoCreditCost(duration, quality);
  const currentTiers = getVideoTiers(duration);

  const STYLES = ["Cinematic", "Anime", "Sci-Fi", "Fantasy", "Documentary", "Noir", "Watercolor"];

  usePollJob(jobId, (res, err) => {
    setLoading(false);
    if (res) {
      setVideoB64(res.video_b64);
      setEnhancedPrompt(res.enhanced_prompt || "");
    }
  }, (pct) => setProgress(pct));

  const generate = async () => {
    if (!prompt) return;
    if (!onUseCredit("video", creditCost)) return;
    setLoading(true);
    setVideoB64(null);
    setProgress(0);
    setJobId(null);
    try {
      const { data } = await axios.post(`${API}/api/video/generate`, {
        prompt, duration, quality, size, enhance_prompt: true,
      });
      setJobId(data.job_id);
    } catch(e) {
      setLoading(false);
      alert("Failed to start video generation: " + (e?.response?.data?.detail || e.message));
    }
  };

  return (
    <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 20 }}>
      <Card>
        <label style={labelStyle}>Video Prompt</label>
        <textarea value={prompt} onChange={e => setPrompt(e.target.value)}
          placeholder={"Describe the scene...\n\nExamples:\n• A knight riding through an enchanted forest\n• Abstract neural network visualization\n• Futuristic city at night"}
          style={{ ...inputStyle, height: 160 }} />

        <div style={{ display: "flex", flexWrap: "wrap", gap: 6, marginBottom: 16, marginTop: 8 }}>
          {STYLES.map(s => (
            <motion.button key={s} whileHover={{ scale: 1.05 }}
              onClick={() => setPrompt(p => p + `, ${s.toLowerCase()} style`)}
              style={{ ...btnStyle, padding: "4px 10px", fontSize: 11 }}
            >{s}</motion.button>
          ))}
        </div>

        <div style={{ marginBottom: 16 }}>
          <label style={labelStyle}>Duration</label>
          <select value={duration} onChange={e => { setDuration(+e.target.value); setQuality("standard"); }} style={selectStyle}>
            <option value={6}>6 seconds (Hailuo budget)</option>
            <option value={8}>8 seconds (Veo / Kling)</option>
            <option value={10}>10 seconds (Kling 3.0)</option>
            <option value={15}>15 seconds (Kling 3.0 max)</option>
          </select>
        </div>

        <QualityTierSelector tiers={currentTiers} selected={quality} onSelect={setQuality} />

        <div style={{ marginBottom: 16 }}>
          <label style={labelStyle}>Resolution</label>
          <select value={size} onChange={e => setSize(e.target.value)} style={selectStyle}>
            <option value="1280x720">1280×720 — HD</option>
            <option value="1920x1080">1920×1080 — Full HD</option>
            <option value="1024x1024">1024×1024 — Square</option>
            <option value="720x1280">720×1280 — Vertical</option>
          </select>
        </div>

        <CreditCostPreview credits={creditCost} label={`${duration}s ${quality}`} />

        <PrimaryButton onClick={generate} loading={loading} disabled={!prompt} style={{ width: "100%" }}>
          ▶ Generate Video — {creditCost} credits
        </PrimaryButton>

        {loading && (
          <div style={{ marginTop: 16 }}>
            <div style={{ display: "flex", justifyContent: "space-between", marginBottom: 4 }}>
              <span style={{ fontSize: 12, color: "#6b7280" }}>
                {progress < 20 ? "Enhancing prompt..." : "Generating video..."}
              </span>
              <span style={{ fontSize: 12, color: "#FF6B6B" }}>{progress}%</span>
            </div>
            <div style={{ height: 4, background: "#1e1e32", borderRadius: 2 }}>
              <motion.div animate={{ width: `${progress}%` }} transition={{ duration: 0.5 }}
                style={{ height: "100%", background: "linear-gradient(90deg, #6C63FF, #FF6B6B)", borderRadius: 2 }} />
            </div>
          </div>
        )}
      </Card>

      <Card>
        {videoB64 ? (
          <>
            <video controls style={{ width: "100%", borderRadius: 8, marginBottom: 12 }}>
              <source src={`data:video/mp4;base64,${videoB64}`} type="video/mp4" />
            </video>
            {enhancedPrompt && (
              <div style={{ background: "#0d0d18", borderLeft: "3px solid #6C63FF",
                borderRadius: 8, padding: 12, marginBottom: 12, fontSize: 12, color: "#9ca3af" }}>
                <div style={{ color: "#6b7280", fontSize: 10, textTransform: "uppercase",
                  letterSpacing: "0.08em", marginBottom: 4 }}>Enhanced prompt</div>
                {enhancedPrompt}
              </div>
            )}
            <motion.button whileHover={{ scale: 1.02 }}
              onClick={() => { const a = document.createElement("a"); a.href = `data:video/mp4;base64,${videoB64}`; a.download = "pyxeloracle_video.mp4"; a.click(); }}
              style={{ ...btnStyle, width: "100%" }}>
              ⬇ Download MP4
            </motion.button>
          </>
        ) : (
          <div style={{ height: 300, display: "flex", alignItems: "center", justifyContent: "center", color: "#2a2a40", fontSize: 48 }}>▶</div>
        )}
      </Card>
    </div>
  );
}



// ── MusicResultPanel (with Tone.js preview) ───────────────────────────────────
function MusicResultPanel({ result, onDownload }) {
  const [playing, setPlaying] = useState(false);
  const [currentSection, setCurrentSection] = useState(0);
  const toneRefs = useRef({ synth: null, bass: null, transport: null, started: false });

  // Parse chord name to Tone.js note array
  const chordToNotes = (chordName) => {
    if (!chordName) return ["C4", "E4", "G4"];
    const [root, quality] = chordName.split(" ");
    const noteMap = { C:"C", "C#":"C#", Db:"Db", D:"D", "D#":"D#", Eb:"Eb",
      E:"E", F:"F", "F#":"F#", Gb:"Gb", G:"G", "G#":"G#", Ab:"Ab",
      A:"A", "A#":"A#", Bb:"Bb", B:"B" };
    const r = noteMap[root] || "C";
    if (!quality) return [`${r}4`, `${r}5`];
    const intervals = {
      maj: [0,4,7], min: [0,3,7], dim: [0,3,6], aug: [0,4,8],
      maj7: [0,4,7,11], min7: [0,3,7,10], dom7: [0,4,7,10],
    };
    const semitones = ["C","C#","D","D#","E","F","F#","G","G#","A","A#","B"];
    const rootIdx = semitones.indexOf(r.replace("b", "").replace("#","#"));
    const ivs = intervals[quality] || intervals.maj;
    return ivs.map(i => {
      const noteIdx = (rootIdx + i) % 12;
      return semitones[noteIdx] + "4";
    });
  };

  const stopMusic = async () => {
    try {
      const T = await getTone();
      T.Transport.stop();
      T.Transport.cancel();
      if (toneRefs.current.synth) toneRefs.current.synth.releaseAll?.();
      if (toneRefs.current.bass) toneRefs.current.bass.releaseAll?.();
    } catch(e) {}
    setPlaying(false);
    setCurrentSection(0);
  };

  const playPreview = async () => {
    if (playing) { await stopMusic(); return; }

    try {
      const T = await getTone();
      await T.start();

      const bpm = result.metadata?.bpm || 120;
      const sections = result.metadata?.sections || [];
      const genre = result.metadata?.genre || "rock";

      T.Transport.bpm.value = bpm;
      T.Transport.cancel();

      // Choose synth type by genre
      let synth, bass;
      if (genre === "rap" || genre === "funk") {
        synth = new Tone.Synth({ oscillator: { type: "sawtooth" }, envelope: { attack: 0.01, decay: 0.1, sustain: 0.3, release: 0.5 } }).toDestination();
      } else if (genre === "classical") {
        synth = new T.PolySynth(T.Synth, {
          oscillator: { type: "triangle" },
          envelope: { attack: 0.05, decay: 0.1, sustain: 0.6, release: 1.2 },
        }).toDestination();
        bass = new T.Synth({
          oscillator: { type: "sine" },
          envelope: { attack: 0.02, decay: 0.1, sustain: 0.8, release: 0.8 },
        }).toDestination();
      } else if (genre === "eurobeat" || genre === "anime") {
        synth = new T.PolySynth(T.Synth, {
          oscillator: { type: "sawtooth" },
          envelope: { attack: 0.01, decay: 0.1, sustain: 0.5, release: 0.3 },
        }).toDestination();
        bass = new T.Synth({
          oscillator: { type: "square" },
          envelope: { attack: 0.01, decay: 0.05, sustain: 0.7, release: 0.1 },
        }).toDestination();
      } else {
        synth = new T.PolySynth(T.Synth, {
          oscillator: { type: "square" },
          envelope: { attack: 0.02, decay: 0.15, sustain: 0.4, release: 0.5 },
        }).toDestination();
        bass = new T.Synth({
          oscillator: { type: "triangle" },
          envelope: { attack: 0.02, decay: 0.1, sustain: 0.8, release: 0.3 },
        }).toDestination();
      }

      // Set volume
      synth.volume.value = -12;
      bass.volume.value = -8;

      toneRefs.current = { synth, bass };

      // Schedule all sections
      let beatOffset = 0;
      const secLen = T.Transport.toSeconds("1m");

      sections.forEach((section, sIdx) => {
        const prog = section.progression || [];
        prog.forEach((chord, barIdx) => {
          const barTime = beatOffset + (barIdx * secLen);
          const notes = chordToNotes(chord);
          const bassNote = notes[0].replace("4", "2");

          // Schedule chord (on beat 1 of each bar)
          T.Transport.schedule((time) => {
            synth.triggerAttackRelease(notes, "2n", time, 0.5);
            setCurrentSection(sIdx);
          }, barTime);

          // Schedule bass (8th notes)
          for (let i = 0; i < 8; i++) {
            const bassTime = barTime + (i * secLen / 8);
            T.Transport.schedule((time) => {
              bass.triggerAttackRelease(bassNote, "8n", time, 0.7);
            }, bassTime);
          }
        });
        beatOffset += prog.length * secLen;
      });

      // Stop at end
      T.Transport.schedule(() => {
        setPlaying(false);
        setCurrentSection(0);
      }, beatOffset);

      T.Transport.start();
      setPlaying(true);

    } catch(e) {
      console.error("Tone.js error:", e);
      alert("Preview failed: " + e.message);
    }
  };

  // Cleanup on unmount
  useEffect(() => {
    return () => { stopMusic(); };
  }, []);

  const meta = result.metadata || {};
  const sections = meta.sections || [];

  return (
    <>
      <div style={{ marginBottom: 16 }}>
        <div style={{ fontSize: 13, fontWeight: 700, color: "#e8e8f0", marginBottom: 8 }}>
          ♪ {meta.genre?.toUpperCase()} / {meta.mood?.toUpperCase()}
        </div>
        <div style={{ display: "flex", gap: 16, fontSize: 12, color: "#9ca3af", marginBottom: 12 }}>
          <span>⏱ {meta.total_seconds}s</span>
          <span>♩ {meta.bpm} BPM</span>
          <span>🎸 {meta.instruments?.length} tracks</span>
        </div>

        {/* Audio preview player */}
        {result.audio_b64 ? (
          <div style={{ background: "#0d0d18", borderRadius: 10, padding: 14, marginBottom: 12,
            border: "1px solid #6C63FF" }}>
            <div style={{ fontSize: 10, color: "#6b7280", textTransform: "uppercase",
              letterSpacing: "0.08em", marginBottom: 8 }}>Preview</div>
            <audio controls style={{ width: "100%", accentColor: "#6C63FF" }}
              src={`data:audio/${result.audio_format || "mp3"};base64,${result.audio_b64}`} />
          </div>
        ) : (
          <div style={{ background: "#0d0d18", borderRadius: 10, padding: 14, marginBottom: 12,
            border: "1px solid #1e1e32", fontSize: 11, color: "#6b7280", textAlign: "center" }}>
            Install FluidSynth to enable audio preview<br/>
            <span style={{ fontSize: 10 }}>Run: python install_fluidsynth.py</span>
          </div>
        )}

        {/* Structure */}
        <div style={{ background: "#0d0d18", borderRadius: 8, padding: 12, marginBottom: 12 }}>
          <div style={{ fontSize: 10, color: "#6b7280", textTransform: "uppercase",
            letterSpacing: "0.08em", marginBottom: 6 }}>Song Structure</div>
          {sections.map((s, i) => (
            <div key={i} style={{ fontSize: 11, marginBottom: 3,
              color: playing && i === currentSection ? "#6C63FF" : "#9ca3af",
              fontWeight: playing && i === currentSection ? 700 : 400,
              transition: "all 0.3s" }}>
              <span style={{ color: playing && i === currentSection ? "#6C63FF" : "#4a4a6a",
                fontWeight: 600, textTransform: "uppercase", marginRight: 8 }}>{s.name}</span>
              {s.progression?.join(" → ")}
            </div>
          ))}
        </div>

        {/* Tracks */}
        <div style={{ background: "#0d0d18", borderRadius: 8, padding: 12, marginBottom: 12 }}>
          <div style={{ fontSize: 10, color: "#6b7280", textTransform: "uppercase",
            letterSpacing: "0.08em", marginBottom: 6 }}>Tracks in ZIP</div>
          {meta.instruments?.map((inst, i) => (
            <div key={i} style={{ fontSize: 11, color: "#9ca3af", marginBottom: 2 }}>
              🎵 {inst}.mid
            </div>
          ))}
        </div>
      </div>

      <PrimaryButton onClick={onDownload} style={{ width: "100%" }}>
        ⬇ Download ZIP (GarageBand / Ableton / Logic)
      </PrimaryButton>
      <div style={{ fontSize: 10, color: "#6b7280", marginTop: 8, textAlign: "center" }}>
        ZIP contains one .mid per instrument + setup instructions
      </div>
    </>
  );
}


// ── PromptInput ───────────────────────────────────────────────────────────────
function PromptInput({ genre, mood, onOptimized, onVocalDetected }) {
  const [raw, setRaw] = useState("");
  const [optimized, setOptimized] = useState("");
  const [loading, setLoading] = useState(false);
  const [charCount, setCharCount] = useState(0);
  const [mode, setMode] = useState("direct"); // "direct" or "optimized"

  const optimize = async () => {
    if (!raw.trim()) return;
    setLoading(true);
    try {
      const { data } = await axios.post(`${API}/api/music/optimize-prompt`, {
        user_description: raw, genre, mood,
      });
      if (data.success) {
        setOptimized(data.optimized_prompt);
        setCharCount(data.length);
        setMode("optimized");
        onOptimized(data.optimized_prompt);
        if (data.detected_vocals && onVocalDetected) onVocalDetected(true);
      }
    } catch(e) { console.error(e); }
    setLoading(false);
  };

  // In direct mode, the raw text IS the prompt
  const handleRawChange = (val) => {
    setRaw(val);
    if (mode === "direct" && val.trim()) {
      onOptimized(val);
      setCharCount(val.length);
    }
  };

  const handleEdit = (val) => {
    setOptimized(val); setCharCount(val.length); onOptimized(val);
  };

  const switchToDirect = () => {
    setMode("direct");
    setOptimized("");
    if (raw.trim()) onOptimized(raw);
    setCharCount(raw.length);
  };

  const charColor = charCount > 480 ? "#FF4444" : charCount > 400 ? "#FFA500" : "#00E5FF";

  return (
    <div style={{ marginBottom: 16 }}>
      <label style={{ fontSize: 11, color: "#6b7280", letterSpacing: "0.08em", display: "block", marginBottom: 6 }}>
        DESCRIBE YOUR SOUND — be specific! Sound effects, voice, instruments, vibes
      </label>
      <textarea value={raw} onChange={e => handleRawChange(e.target.value)}
        placeholder={"Describe exactly what you want — be creative!\n\nExamples:\n• epic anime battle music with choir chanting and orchestral hits\n• chill lo-fi with rain sounds and a girl humming\n• hard techno with distorted vocal samples saying 'let's go'"}
        rows={3}
        style={{ width: "100%", background: "rgba(255,255,255,0.06)",
          border: "1px solid rgba(255,255,255,0.12)", borderRadius: 8,
          padding: "10px 14px", color: "#fff", fontSize: 13, outline: "none",
          fontFamily: "inherit", resize: "vertical", boxSizing: "border-box",
          marginBottom: 8 }} />

      <div style={{ display: "flex", gap: 8, marginBottom: 8 }}>
        <div style={{ display: "flex", gap: 4, flex: 1 }}>
          <motion.button whileHover={{ scale: 1.02 }}
            onClick={switchToDirect}
            style={{
              flex: 1, padding: "6px 12px", fontSize: 11, cursor: "pointer",
              background: mode === "direct" ? "rgba(0,229,255,0.15)" : "#1e1e32",
              border: `1px solid ${mode === "direct" ? "rgba(0,229,255,0.4)" : "#2a2a40"}`,
              borderRadius: 8, color: mode === "direct" ? "#00E5FF" : "#6b7280",
              fontWeight: mode === "direct" ? 700 : 400,
            }}>
            → Direct to Suno
          </motion.button>
          <motion.button whileHover={{ scale: 1.02 }}
            onClick={optimize} disabled={loading || !raw.trim()}
            style={{
              flex: 1, padding: "6px 12px", fontSize: 11, cursor: "pointer",
              background: mode === "optimized" ? "rgba(108,99,255,0.15)" : "#1e1e32",
              border: `1px solid ${mode === "optimized" ? "rgba(108,99,255,0.4)" : "#2a2a40"}`,
              borderRadius: 8, color: mode === "optimized" ? "#6C63FF" : "#6b7280",
              fontWeight: mode === "optimized" ? 700 : 400,
            }}>
            {loading ? "..." : "✦ AI Optimize"}
          </motion.button>
        </div>
      </div>

      {mode === "direct" && raw.trim() && (
        <div style={{ fontSize: 10, color: "#4a4a6a", marginBottom: 4 }}>
          Your prompt goes to Suno exactly as written · {raw.length}/500 chars
          {raw.length > 500 && <span style={{ color: "#FF4444" }}> — will be trimmed</span>}
        </div>
      )}

      {mode === "optimized" && optimized && (
        <div>
          <div style={{ display: "flex", justifyContent: "space-between", marginBottom: 4 }}>
            <label style={{ fontSize: 11, color: "#6b7280" }}>AI-OPTIMIZED PROMPT (editable)</label>
            <span style={{ fontSize: 11, color: charColor }}>{charCount}/500</span>
          </div>
          <textarea value={optimized} onChange={e => handleEdit(e.target.value)} rows={3}
            style={{ width: "100%", background: "rgba(0,229,255,0.05)",
              border: `1px solid ${charColor}44`, borderRadius: 8,
              padding: "10px 14px", color: "#e8e8f0", fontSize: 12, outline: "none",
              fontFamily: "inherit", resize: "vertical", boxSizing: "border-box" }} />
          <div style={{ fontSize: 10, color: "#4a4a6a", marginTop: 2 }}>
            This is what Suno receives. Edit freely or switch to Direct mode.
          </div>
        </div>
      )}
    </div>
  );
}

// ── InstrumentPanel ───────────────────────────────────────────────────────────
function InstrumentPanel({ panel, zipB64, filename }) {
  if (!panel || panel.length === 0) return null;
  const freqColor = { low: "#FF6B6B", mid: "#00E5FF", high: "#FFE066" };
  const [copied, setCopied] = useState(null);

  const downloadZip = () => {
    const bytes = Uint8Array.from(atob(zipB64), c => c.charCodeAt(0));
    const blob = new Blob([bytes], { type: "application/zip" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a"); a.href = url; a.download = filename; a.click();
    URL.revokeObjectURL(url);
  };

  const copyPatch = (patch, idx) => {
    navigator.clipboard.writeText(patch);
    setCopied(idx); setTimeout(() => setCopied(null), 1500);
  };

  return (
    <div style={{ marginTop: 20 }}>
      <div style={{ fontSize: 11, color: "#6b7280", letterSpacing: "0.08em", marginBottom: 10 }}>
        GARAGEBAND TRACK SETUP
      </div>
      <button onClick={downloadZip}
        style={{ width: "100%", background: "rgba(0,229,255,0.1)",
          border: "1px solid rgba(0,229,255,0.3)", borderRadius: 8,
          color: "#00E5FF", padding: 10, cursor: "pointer", fontSize: 12, marginBottom: 12 }}>
        ↓ Download all MIDI + GarageBand setup
      </button>
      <div style={{ display: "flex", flexDirection: "column", gap: 5 }}>
        {panel.map((t, i) => (
          <div key={i} style={{ background: "rgba(255,255,255,0.04)",
            border: "1px solid rgba(255,255,255,0.08)", borderRadius: 8,
            padding: "8px 12px", display: "flex", alignItems: "center", gap: 10 }}>
            <div style={{ width: 28, height: 28, borderRadius: 6, flexShrink: 0,
              background: `${freqColor[t.freq] || "#888"}22`,
              border: `${freqColor[t.freq] || "#888"}44`,
              display: "flex", alignItems: "center", justifyContent: "center",
              fontSize: 7, color: `${freqColor[t.freq] || "#888"}`, fontWeight: 700 }}>
              {(t.freq || "mid").toUpperCase()}
            </div>
            <div style={{ flex: 1, minWidth: 0 }}>
              <div style={{ fontSize: 12, color: "#e0e0e0", fontWeight: 500 }}>{t.description}</div>
              <div style={{ fontSize: 10, color: "#555", overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{t.garageband_patch}</div>
            </div>
            <button onClick={() => copyPatch(t.garageband_patch, i)}
              style={{ background: "rgba(255,255,255,0.06)", border: "1px solid rgba(255,255,255,0.12)",
                borderRadius: 6, color: copied === i ? "#00E5FF" : "#888",
                padding: "4px 8px", cursor: "pointer", fontSize: 10, flexShrink: 0 }}>
              {copied === i ? "✓" : "Copy"}
            </button>
          </div>
        ))}
      </div>
      <div style={{ marginTop: 12, background: "rgba(0,229,255,0.05)",
        border: "1px solid rgba(0,229,255,0.15)", borderRadius: 8, padding: 12 }}>
        <div style={{ fontSize: 11, color: "#00E5FF", fontWeight: 600, marginBottom: 8 }}>
          HOW TO LOAD IN GARAGEBAND — step by step
        </div>
        <div style={{ fontSize: 11, color: "#aaa", lineHeight: 1.8 }}>
          <b style={{ color: "#e0e0e0" }}>Step 1.</b> Open GarageBand → tap <b style={{ color: "#e0e0e0" }}>New Project</b><br/>
          <b style={{ color: "#e0e0e0" }}>Step 2.</b> Download the ZIP above and unzip it<br/>
          <b style={{ color: "#e0e0e0" }}>Step 3.</b> For each track below:<br/>
          &nbsp;&nbsp;• In GarageBand tap the <b style={{ color: "#e0e0e0" }}>+ button</b> → <b style={{ color: "#e0e0e0" }}>Software Instrument</b><br/>
          &nbsp;&nbsp;• Drag the <b style={{ color: "#e0e0e0" }}>.mid file</b> from the ZIP onto the new track<br/>
          &nbsp;&nbsp;• Click the instrument name on the left → find the patch in the list<br/>
          &nbsp;&nbsp;• Tap <b style={{ color: "#e0e0e0" }}>Copy</b> on each track below to copy the patch name<br/>
          <b style={{ color: "#e0e0e0" }}>Step 4.</b> Set the BPM at the top to match the number in the ZIP<br/>
          <b style={{ color: "#e0e0e0" }}>Step 5.</b> Press Play 🎵
        </div>
      </div>
    </div>
  );
}

// ── MusicTab ──────────────────────────────────────────────────────────────────
function MusicTab({ onUseCredit }) {
  const MOODS = ["melancholic","triumphant","tense","euphoric","mysterious","romantic","aggressive","peaceful"];
  const GENRES = ["rock","country","anime","eurobeat","classical","jazz","funk","rap","cinema"];
  const STRUCTURES = ["short","standard","extended","loop"];
  const MOOD_DESCRIPTIONS = {
    melancholic:"Slow, minor, sparse",triumphant:"March-like, major, powerful",
    tense:"Syncopated, unstable, dramatic",euphoric:"Driving, bright, energetic",
    mysterious:"Sparse, phrygian, unexpected",romantic:"Flowing, legato, expressive",
    aggressive:"Fast, heavy, dissonant",peaceful:"Slow, consonant, gentle",
  };
  const GENRE_DESCRIPTIONS = {
    rock:"Power chords, blues riffs, backbeat",country:"Open chords, boom-chick bass, shuffle",
    anime:"Emotional minor, melodic bass, dramatic fills",eurobeat:"Fast 4-on-floor, synth bass, 150+ BPM",
    classical:"Alberti bass, voice leading, no drums",funk:"Off-beat stabs, ghost snare, syncopated groove",rap:"Dark synth loop, 808 bass, boom-bap drums",jazz:"Walking bass, swing, extended chords",
  };

  const [mood, setMood] = useState("melancholic");
  const [genre, setGenre] = useState("rock");
  const [structure, setStructure] = useState("standard");
  const [bpm, setBpm] = useState("");
  const [musicianMode, setMusicianMode] = useState(false);
  const [customChords, setCustomChords] = useState("");
  const [loading, setLoading] = useState(false);
  const [result, setResult] = useState(null);
  const [error, setError] = useState(null);
  const [sunoPrompt, setSunoPrompt] = useState("");
  const [useSuno, setUseSuno] = useState(true);
  const [songTitle, setSongTitle] = useState("");
  const [lyrics, setLyrics] = useState("");
  const [instrumental, setInstrumental] = useState(true);
  const [musicQuality, setMusicQuality] = useState("standard");
  const [promptOnly, setPromptOnly] = useState(false);
  const [vocalStyle, setVocalStyle] = useState("samples"); // "samples" or "full"
  const [vocalText, setVocalText] = useState(""); // exact text for vocal samples
  const [vocalMode, setVocalMode] = useState("chorus"); // "jpop_hook", "jpop_rap", or "chorus"
  const [voiceGender, setVoiceGender] = useState("male"); // "male" or "female"
  const [sfx, setSfx] = useState([]); // custom sound effects list
  const [sfxInput, setSfxInput] = useState(""); // current SFX input field

  const musicCreditCost = MUSIC_TIERS.find(t => t.quality === musicQuality)?.credits || 5;

  // Toggle genre/mood — click again to deselect
  const toggleMood = (m) => setMood(prev => prev === m ? null : m);
  const toggleGenre = (g) => setGenre(prev => prev === g ? null : g);

  const generate = async () => {
    // In prompt-only mode, require a prompt
    if (promptOnly && !sunoPrompt.trim()) {
      setError("Write a prompt describing the song you want");
      return;
    }
    if (!onUseCredit("music", musicCreditCost)) return;
    setLoading(true); setResult(null); setError(null);
    try {
      const body = {
        structure,
        use_suno: musicQuality !== "economic",
        instrumental,
        prompt_only: promptOnly,
      };
      // Only send genre/mood if not in prompt-only mode and they're selected
      if (!promptOnly && genre) body.genre = genre;
      if (!promptOnly && mood) body.mood = mood;
      if (promptOnly) {
        // Set defaults for MIDI skeleton
        body.genre = genre || "rock";
        body.mood = mood || "melancholic";
      }
      if (bpm && parseInt(bpm) > 0) body.bpm = parseInt(bpm);
      if (sunoPrompt.trim()) body.suno_prompt = sunoPrompt;
      if (songTitle.trim()) body.song_title = songTitle;
      // Vocal handling — full vocals need instrumental=false for Suno
      if (!instrumental && vocalStyle === "full") {
        body.vocal_style = "full";
        body.instrumental = false;
        if (lyrics.trim()) body.lyrics = lyrics;
      }
      // Vocal samples + SFX are ALWAYS sent — they're post-processing
      // (TTS + Freesound overlay), not part of Suno generation
      if (vocalText.trim()) {
        body.vocal_style = body.vocal_style || "samples";
        body.vocal_text = vocalText;
        body.vocal_mode = vocalMode;
        body.voice_gender = voiceGender;
      }
      if (musicianMode && customChords.trim()) {
        body.custom_chords = customChords.split(",").map(c => c.trim()).filter(Boolean);
      }
      if (sfx.length > 0) {
        body.sfx = sfx;
      }
      const { data } = await axios.post(`${API}/api/music/generate`, body, { timeout: 480000 });
      if (data.success) {
        setResult(data);
        if (data.warnings && data.warnings.length > 0) {
          data.warnings.filter(w => w).forEach(w => console.warn("[Pyxel]", w));
        }
      }
      else setError(data.error || "Generation failed");
    } catch(e) {
      setError(e?.response?.data?.detail || e.message || "Failed");
    } finally { setLoading(false); }
  };

  const download = () => {
    if (!result) return;
    const a = document.createElement("a");
    a.href = `data:application/zip;base64,${result.zip_b64}`;
    a.download = result.filename || "pyxeloracle_music.zip";
    a.click();
  };

  return (
    <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 20 }}>
      <Card>
        {/* ── Prompt-only toggle ── */}
        <div style={{ display: "flex", alignItems: "center", gap: 8, marginBottom: 16,
          padding: "10px 14px", background: promptOnly ? "rgba(0,229,255,0.08)" : "rgba(255,255,255,0.02)",
          border: `1px solid ${promptOnly ? "rgba(0,229,255,0.3)" : "#1e1e32"}`,
          borderRadius: 10, transition: "all 0.2s" }}>
          <div onClick={() => setPromptOnly(v => !v)}
            style={{ width: 36, height: 20, borderRadius: 10, cursor: "pointer",
              background: promptOnly ? "#00E5FF" : "#1e1e32", position: "relative",
              transition: "background 0.2s", border: "1px solid #2a2a40", flexShrink: 0 }}>
            <div style={{ position: "absolute", top: 2,
              left: promptOnly ? 18 : 2, width: 14, height: 14,
              borderRadius: "50%", background: "#fff", transition: "left 0.2s" }} />
          </div>
          <div>
            <span style={{ fontSize: 12, fontWeight: 700, color: promptOnly ? "#00E5FF" : "#6b7280" }}>
              Prompt-only mode
            </span>
            <span style={{ fontSize: 10, color: "#4a4a6a", marginLeft: 8 }}>
              {promptOnly ? "Genre & mood from your prompt" : "Pick genre + mood below"}
            </span>
          </div>
        </div>

        {/* ── Genre & Mood (dimmed in prompt-only mode) ── */}
        <div style={{ opacity: promptOnly ? 0.35 : 1, pointerEvents: promptOnly ? "none" : "auto",
          transition: "opacity 0.3s" }}>
          <label style={labelStyle}>Mood {!promptOnly && <span style={{ color: "#4a4a6a", fontWeight: 400 }}>(click again to deselect)</span>}</label>
          <div style={{ display: "flex", flexWrap: "wrap", gap: 6, marginBottom: 16 }}>
            {MOODS.map(m => (
              <motion.button key={m} whileHover={{ scale: 1.05 }}
                onClick={() => toggleMood(m)}
                style={{ ...btnStyle, padding: "6px 12px", fontSize: 12,
                  background: mood === m ? "#6C63FF" : undefined,
                  color: mood === m ? "#fff" : undefined,
                  border: mood === m ? "1px solid #6C63FF" : undefined }}>
                {m}
              </motion.button>
            ))}
          </div>
          {mood && !promptOnly && <div style={{ fontSize: 11, color: "#6b7280", marginBottom: 12, marginTop: -8 }}>{MOOD_DESCRIPTIONS[mood]}</div>}

          <label style={labelStyle}>Genre {!promptOnly && <span style={{ color: "#4a4a6a", fontWeight: 400 }}>(click again to deselect)</span>}</label>
          <div style={{ display: "flex", flexWrap: "wrap", gap: 6, marginBottom: 4 }}>
            {GENRES.map(g => (
              <motion.button key={g} whileHover={{ scale: 1.05 }}
                onClick={() => toggleGenre(g)}
                style={{ ...btnStyle, padding: "6px 12px", fontSize: 12,
                  background: genre === g ? "#00E5FF22" : undefined,
                  color: genre === g ? "#00E5FF" : undefined,
                  border: genre === g ? "1px solid #00E5FF" : undefined }}>
                {g}
              </motion.button>
            ))}
          </div>
          {genre && !promptOnly && <div style={{ fontSize: 11, color: "#6b7280", marginBottom: 12 }}>{GENRE_DESCRIPTIONS[genre]}</div>}
        </div>

        <div style={{ display: "flex", gap: 12, marginBottom: 16 }}>
          <div style={{ flex: 1 }}>
            <label style={labelStyle}>Structure</label>
            <select value={structure} onChange={e => setStructure(e.target.value)} style={selectStyle}>
              <option value="short">Short (~1 min)</option>
              <option value="standard">Standard (~2-3 min)</option>
              <option value="extended">Extended (~4 min)</option>
            </select>
          </div>
          <div style={{ flex: 1 }}>
            <label style={labelStyle}>BPM (optional)</label>
            <input type="number" value={bpm} onChange={e => setBpm(e.target.value)}
              placeholder="Auto" min={40} max={220}
              style={{ ...inputStyle, height: 38 }} />
          </div>
        </div>

        <div style={{ display: "flex", alignItems: "center", gap: 8, marginBottom: 12 }}>
          <div onClick={() => setMusicianMode(v => !v)}
            style={{ width: 36, height: 20, borderRadius: 10, cursor: "pointer",
              background: musicianMode ? "#FF6B6B" : "#1e1e32", position: "relative",
              transition: "background 0.2s", border: "1px solid #2a2a40" }}>
            <motion.div animate={{ x: musicianMode ? 16 : 2 }}
              style={{ position: "absolute", top: 2, width: 14, height: 14,
                borderRadius: "50%", background: "#fff" }} />
          </div>
          <span style={{ fontSize: 12, color: musicianMode ? "#FF6B6B" : "#6b7280" }}>
            Musician Mode (custom chords)
          </span>
        </div>

        {musicianMode && (
          <>
            <label style={labelStyle}>Custom Chord Progression</label>
            <textarea value={customChords} onChange={e => setCustomChords(e.target.value)}
              placeholder={"Comma-separated chords, e.g.:\nC min, F min, Ab maj, Bb maj\n\nValid formats: C min, F# dim, Eb maj, G maj7"}
              style={{ ...inputStyle, height: 80, fontSize: 11 }} />
          </>
        )}

        <div style={{ marginBottom: 14 }}>
          <label style={labelStyle}>Song Title (optional)</label>
          <input value={songTitle} onChange={e => setSongTitle(e.target.value)}
            placeholder="Leave blank for auto-generated title"
            style={{ ...inputStyle, height: 38 }} />
        </div>

        <div style={{ display: "flex", alignItems: "center", gap: 8, marginBottom: 14 }}>
          <div onClick={() => setInstrumental(v => !v)}
            style={{ width: 36, height: 20, borderRadius: 10, cursor: "pointer",
              background: !instrumental ? "#FF6B6B" : "#1e1e32", position: "relative",
              transition: "background 0.2s", border: "1px solid #2a2a40" }}>
            <div style={{ position: "absolute", top: 2,
              left: !instrumental ? 18 : 2, width: 14, height: 14,
              borderRadius: "50%", background: "#fff", transition: "left 0.2s" }} />
          </div>
          <span style={{ fontSize: 12, color: !instrumental ? "#FF6B6B" : "#6b7280" }}>
            {instrumental ? "Instrumental (Suno generates no singing)" : "Full vocals mode (Suno generates singing)"}
          </span>
        </div>

        {!instrumental && (
          <div style={{ marginBottom: 14 }}>
            <label style={labelStyle}>Lyrics (for full vocal track)</label>
            <textarea value={lyrics} onChange={e => setLyrics(e.target.value)}
              placeholder={"Write your lyrics here...\n\n[Verse]\nYour lyrics...\n\n[Chorus]\nYour chorus..."}
              style={{ ...inputStyle, height: 120, fontSize: 12 }} />
          </div>
        )}

        {/* ── Vocal Samples ── */}
        <div style={{ marginBottom: 14 }}>
          <label style={labelStyle}>
            Vocal Samples (chant/hook phrases)
          </label>
          <div style={{ fontSize: 10, color: "#4a4a6a", marginBottom: 6 }}>
            Separate phrases with commas. These become sung/chanted vocal hooks in your track.
            Costs 1 extra Suno credit (chorus mode) or built into the main song (J-pop hook).
          </div>
          <textarea value={vocalText} onChange={e => setVocalText(e.target.value)}
            placeholder={'e.g. mmm... dubito!, let\'s go!, Passato... Passato...\n\nEach phrase becomes a sung vocal hook in your track.'}
            rows={2}
            style={{ ...inputStyle, fontSize: 12 }} />
          {vocalText.trim() && (
            <>
              <div style={{ display: "flex", flexWrap: "wrap", gap: 4, marginTop: 6 }}>
                {vocalText.split(",").filter(t => t.trim()).map((t, i) => (
                  <span key={i} style={{
                    background: "rgba(245,158,11,0.1)", border: "1px solid rgba(245,158,11,0.3)",
                    borderRadius: 6, padding: "2px 8px", fontSize: 10, color: "#F59E0B",
                  }}>🗣 {t.trim()}</span>
                ))}
              </div>

              {/* Voice gender */}
              <div style={{ display: "flex", gap: 6, marginTop: 8, alignItems: "center" }}>
                <span style={{ fontSize: 10, color: "#6b7280", minWidth: 40 }}>Voice:</span>
                {["male", "female"].map(g => (
                  <motion.button key={g} whileHover={{ scale: 1.02 }}
                    onClick={() => setVoiceGender(g)}
                    style={{
                      padding: "4px 12px", fontSize: 10, cursor: "pointer",
                      background: voiceGender === g ? "rgba(108,99,255,0.15)" : "#0d0d18",
                      border: `1px solid ${voiceGender === g ? "#6C63FF" : "#1e1e32"}`,
                      borderRadius: 6, color: voiceGender === g ? "#6C63FF" : "#6b7280",
                      fontWeight: voiceGender === g ? 700 : 400,
                    }}>
                    {g === "male" ? "♂ Male" : "♀ Female"}
                  </motion.button>
                ))}
              </div>

              {/* Vocal mode selector */}
              <div style={{ display: "flex", gap: 6, marginTop: 8 }}>
                {genre === "anime" && (
                  <>
                    <motion.button whileHover={{ scale: 1.02 }}
                      onClick={() => setVocalMode("jpop_hook")}
                      style={{
                        flex: 1, padding: "6px 10px", fontSize: 10, cursor: "pointer",
                        background: vocalMode === "jpop_hook" ? "rgba(0,229,255,0.15)" : "#0d0d18",
                        border: `1px solid ${vocalMode === "jpop_hook" ? "#00E5FF" : "#1e1e32"}`,
                        borderRadius: 8, color: vocalMode === "jpop_hook" ? "#00E5FF" : "#6b7280",
                        fontWeight: vocalMode === "jpop_hook" ? 700 : 400, textAlign: "left",
                      }}>
                      <div style={{ fontWeight: 700 }}>J-pop Sung</div>
                      <div style={{ fontSize: 9, color: "#4a4a6a" }}>Sung with Japanese filler. Vocals as background, not lead.</div>
                    </motion.button>
                    <motion.button whileHover={{ scale: 1.02 }}
                      onClick={() => setVocalMode("jpop_rap")}
                      style={{
                        flex: 1, padding: "6px 10px", fontSize: 10, cursor: "pointer",
                        background: vocalMode === "jpop_rap" ? "rgba(255,107,107,0.15)" : "#0d0d18",
                        border: `1px solid ${vocalMode === "jpop_rap" ? "#FF6B6B" : "#1e1e32"}`,
                        borderRadius: 8, color: vocalMode === "jpop_rap" ? "#FF6B6B" : "#6b7280",
                        fontWeight: vocalMode === "jpop_rap" ? 700 : 400, textAlign: "left",
                      }}>
                      <div style={{ fontWeight: 700 }}>J-pop Rap</div>
                      <div style={{ fontSize: 9, color: "#4a4a6a" }}>Rap delivery with Japanese flow. Fast rhythmic, not melodic.</div>
                    </motion.button>
                  </>
                )}
                <motion.button whileHover={{ scale: 1.02 }}
                  onClick={() => setVocalMode("chorus")}
                  style={{
                    flex: 1, padding: "6px 10px", fontSize: 10, cursor: "pointer",
                    background: vocalMode === "chorus" ? "rgba(108,99,255,0.15)" : "#0d0d18",
                    border: `1px solid ${vocalMode === "chorus" ? "#6C63FF" : "#1e1e32"}`,
                    borderRadius: 8, color: vocalMode === "chorus" ? "#6C63FF" : "#6b7280",
                    fontWeight: vocalMode === "chorus" ? 700 : 400, textAlign: "left",
                  }}>
                  <div style={{ fontWeight: 700 }}>Background Chorus</div>
                  <div style={{ fontSize: 9, color: "#4a4a6a" }}>Separate acapella overlay. All genres.</div>
                </motion.button>
              </div>
            </>
          )}
        </div>

        {/* ── Custom Sound Effects ── */}
        <div style={{ marginBottom: 14 }}>
          <label style={labelStyle}>Custom Sound Effects (optional)</label>
          <div style={{ display: "flex", gap: 6, marginBottom: 6 }}>
            <input value={sfxInput} onChange={e => setSfxInput(e.target.value)}
              onKeyDown={e => {
                if (e.key === "Enter" && sfxInput.trim()) {
                  if (sfx.length >= 3) { alert("Max 3 sound effects — fewer effects = better placement quality"); return; }
                  setSfx(prev => [...prev, sfxInput.trim()]);
                  setSfxInput("");
                }
              }}
              placeholder="e.g. monkey screams, ferrari roar, thunder..."
              style={{ flex: 1, background: "rgba(255,255,255,0.06)",
                border: "1px solid rgba(255,255,255,0.12)", borderRadius: 8,
                padding: "8px 12px", color: "#fff", fontSize: 12, outline: "none" }} />
            <motion.button whileHover={{ scale: 1.05 }}
              onClick={() => {
                if (sfxInput.trim()) {
                  if (sfx.length >= 3) { alert("Max 3 sound effects"); return; }
                  setSfx(prev => [...prev, sfxInput.trim()]);
                  setSfxInput("");
                }
              }}
              style={{ background: "rgba(245,158,11,0.15)", border: "1px solid rgba(245,158,11,0.4)",
                borderRadius: 8, color: "#F59E0B", padding: "0 14px", cursor: "pointer",
                fontSize: 14, fontWeight: 700 }}>
              +
            </motion.button>
          </div>
          {sfx.length > 0 && (
            <div style={{ display: "flex", flexWrap: "wrap", gap: 6 }}>
              {sfx.map((s, i) => (
                <motion.div key={i} initial={{ scale: 0 }} animate={{ scale: 1 }}
                  style={{
                    display: "flex", alignItems: "center", gap: 6,
                    background: "rgba(245,158,11,0.1)", border: "1px solid rgba(245,158,11,0.3)",
                    borderRadius: 8, padding: "4px 10px", fontSize: 11, color: "#F59E0B",
                  }}>
                  <span>🔊 {s}</span>
                  <span onClick={() => setSfx(prev => prev.filter((_, j) => j !== i))}
                    style={{ cursor: "pointer", color: "#FF6B6B", fontWeight: 700, fontSize: 13,
                      marginLeft: 2 }}>×</span>
                </motion.div>
              ))}
            </div>
          )}
          {sfx.length === 0 && (
            <div style={{ fontSize: 10, color: "#4a4a6a" }}>
              Add up to 3 real sound effects (from Freesound.org) — type and press Enter
            </div>
          )}
        </div>

        <PromptInput genre={genre || "rock"} mood={mood || "melancholic"}
          onOptimized={setSunoPrompt}
          onVocalDetected={(v) => {
            if (v && instrumental) {
              setInstrumental(false);
              setVocalStyle("samples"); // default to samples, not full singing
            }
          }} />

        {promptOnly && !sunoPrompt.trim() && (
          <div style={{ fontSize: 11, color: "#F59E0B", marginBottom: 8 }}>
            ↑ Describe the song you want above — genre, mood, style, instruments, everything
          </div>
        )}

        <QualityTierSelector tiers={MUSIC_TIERS} selected={musicQuality}
          onSelect={(q) => { setMusicQuality(q); setUseSuno(q !== "economic"); }}
          compact />

        <CreditCostPreview credits={musicCreditCost}
          label={musicQuality === "economic" ? "MIDI only" : "Suno AI"} />

        <PrimaryButton onClick={generate} loading={loading} style={{ width: "100%", marginTop: 8 }}>
          ♪ Generate Music — {musicCreditCost} credits
        </PrimaryButton>
        {error && <div style={{ color: "#FF6B6B", fontSize: 12, marginTop: 8 }}>{error}</div>}
      </Card>

      <Card>
        {result ? (
          <>
            <MusicResultPanel result={result} onDownload={download} />
            {result.warnings && result.warnings.filter(w => w).length > 0 && (
              <div style={{ marginBottom: 12, padding: "8px 12px",
                background: "rgba(245,158,11,0.08)", border: "1px solid rgba(245,158,11,0.3)",
                borderRadius: 8 }}>
                {result.warnings.filter(w => w).map((w, i) => (
                  <div key={i} style={{ fontSize: 11, color: "#F59E0B", marginBottom: 2 }}>⚠ {w}</div>
                ))}
              </div>
            )}
            {result.instrument_panel && (
              <InstrumentPanel panel={result.instrument_panel} zipB64={result.zip_b64} filename={result.filename} />
            )}
          </>
        ) : (
          <div style={{ height: 300, display: "flex", flexDirection: "column",
            alignItems: "center", justifyContent: "center", gap: 12, color: "#2a2a40" }}>
            <span style={{ fontSize: 48 }}>♪</span>
            <span style={{ fontSize: 13, color: "#3a3a50" }}>
              Choose mood + genre and generate
            </span>
          </div>
        )}
      </Card>
    </div>
  );
}

function PlansTab({ currentPlan, onChangePlan }) {
  const [showCosts, setShowCosts] = useState(false);
  return (
    <div>
      <div style={{ textAlign: "center", marginBottom: 32 }}>
        <div style={{ fontSize: 28, fontWeight: 800, color: "#e8e8f0" }}>Choose your plan</div>
        <div style={{ color: "#6b7280", marginTop: 4, fontSize: 14 }}>
          All plans use a unified credit system. Credits never expire within your billing period.
        </div>
      </div>

      <div style={{ display: "grid", gridTemplateColumns: "repeat(4, 1fr)", gap: 16, marginBottom: 32 }}>
        {Object.entries(PLANS).map(([key, plan]) => {
          const isCurrent = currentPlan === key;
          return (
            <motion.div key={key} whileHover={{ scale: 1.01 }}
              style={{
                background: "#13131f",
                border: isCurrent ? `2px solid ${plan.color}` : "1px solid #1e1e32",
                borderRadius: 16, padding: 20,
                boxShadow: isCurrent ? `0 0 24px ${plan.color}15` : "none",
              }}>
              <div style={{ fontSize: 16, fontWeight: 800, color: plan.color }}>{plan.label}</div>
              <div style={{ fontSize: 26, fontWeight: 900, color: "#e8e8f0", margin: "6px 0 2px" }}>
                {plan.price}
                <span style={{ fontSize: 12, color: "#6b7280", fontWeight: 400 }}>
                  {plan.monthly ? "/mo" : " forever"}
                </span>
              </div>
              <div style={{ fontSize: 11, color: "#6b7280", marginBottom: 12 }}>{plan.tagline}</div>
              <div style={{ borderTop: "1px solid #1e1e32", paddingTop: 12, marginBottom: 16 }}>
                {plan.perks.map((perk, i) => (
                  <div key={i} style={{ color: "#9ca3af", fontSize: 11, marginBottom: 6, lineHeight: 1.4 }}>
                    ✦ {perk}
                  </div>
                ))}
              </div>
              <PrimaryButton onClick={() => onChangePlan(key)} disabled={isCurrent}
                style={{
                  width: "100%", justifyContent: "center", fontSize: 12,
                  background: isCurrent ? "#1e1e32" : `linear-gradient(135deg, ${plan.color}, ${plan.color}88)`,
                  color: isCurrent ? "#6b7280" : "#000",
                }}>
                {isCurrent ? "Current Plan" : `Get ${plan.label}`}
              </PrimaryButton>
            </motion.div>
          );
        })}
      </div>

      <div style={{ background: "#13131f", border: "1px solid #1e1e32", borderRadius: 12, padding: 20 }}>
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 12 }}>
          <div style={{ fontWeight: 700, color: "#e8e8f0", fontSize: 14 }}>Credit costs per action</div>
          <motion.button whileHover={{ scale: 1.02 }} onClick={() => setShowCosts(v => !v)}
            style={{ ...btnStyle, fontSize: 11 }}>{showCosts ? "Hide" : "Show"}</motion.button>
        </div>
        <AnimatePresence>
          {showCosts && (
            <motion.div initial={{ height: 0, opacity: 0 }} animate={{ height: "auto", opacity: 1 }}
              exit={{ height: 0, opacity: 0 }} style={{ overflow: "hidden" }}>
              <div style={{ display: "grid", gridTemplateColumns: "1fr 80px 1fr", gap: "6px 16px",
                fontSize: 12, color: "#9ca3af" }}>
                <div style={{ color: "#6b7280", fontWeight: 700 }}>Action</div>
                <div style={{ color: "#6b7280", fontWeight: 700 }}>Credits</div>
                <div style={{ color: "#6b7280", fontWeight: 700 }}>Details</div>
                {Object.entries(CREDIT_COSTS).map(([action, {credits, detail}]) => (
                  <>
                    <div key={action}>{action}</div>
                    <div style={{ color: "#6C63FF", fontWeight: 700 }}>{credits}</div>
                    <div style={{ color: "#6b7280" }}>{detail}</div>
                  </>
                ))}
              </div>
            </motion.div>
          )}
        </AnimatePresence>
      </div>
    </div>
  );
}

// ── Shared styles ─────────────────────────────────────────────────────────────
const labelStyle = { display: "block", fontSize: 11, color: "#6b7280", textTransform: "uppercase", letterSpacing: "0.08em", marginBottom: 6, fontWeight: 700 };
const inputStyle = { width: "100%", background: "#0d0d18", border: "1px solid #1e1e32", borderRadius: 10, padding: "10px 12px", color: "#e8e8f0", fontSize: 13, fontFamily: "inherit", outline: "none", boxSizing: "border-box" };
const selectStyle = { background: "#0d0d18", border: "1px solid #1e1e32", borderRadius: 8, padding: "8px 12px", color: "#e8e8f0", fontSize: 13, cursor: "pointer", outline: "none" };
const btnStyle = { background: "#1e1e32", border: "1px solid #2a2a40", borderRadius: 8, padding: "8px 14px", color: "#e8e8f0", fontSize: 12, cursor: "pointer", fontWeight: 600 };


function BookTab({ onUseCredit }) {
  const USER_ID = "default_user";
  const [file, setFile] = useState(null);
  const [title, setTitle] = useState("");
  const [maxDuration, setMaxDuration] = useState(90);
  const [analysing, setAnalysing] = useState(false);
  const [analysis, setAnalysis] = useState(null);
  const [projects, setProjects] = useState([]);
  const [activeProject, setActiveProject] = useState(null);
  const [activeScene, setActiveScene] = useState(null);
  const [sceneJobId, setSceneJobId] = useState(null);
  const [sceneLoading, setSceneLoading] = useState(false);
  const [sceneResult, setSceneResult] = useState(null);
  const [movieQuality, setMovieQuality] = useState("standard");

  const sceneCreditCost = MOVIE_SCENE_TIERS.find(t => t.quality === movieQuality)?.credits || 25;

  useEffect(() => { loadProjects(); }, []);

  const loadProjects = async () => {
    try {
      const { data } = await axios.get(`${API}/api/book/projects/${USER_ID}`);
      setProjects(data);
    } catch {}
  };

  usePollJob(sceneJobId, (res, err) => {
    setSceneLoading(false);
    if (res) setSceneResult(res);
    if (err) alert("Scene generation failed: " + err);
  }, (pct) => {});

  const analyseBook = async () => {
    if (!file) return;
    setAnalysing(true);
    const form = new FormData();
    form.append("file", file);
    form.append("title", title || file.name.replace(/\.[^/.]+$/, ""));
    form.append("max_duration_min", maxDuration);
    try {
      const { data } = await axios.post(`${API}/api/book/analyse`, form, { timeout: 120000 });
      if (data.error) { alert("Analysis error: " + data.error); return; }
      setAnalysis(data);
    } catch(e) {
      alert("Analysis failed: " + (e?.response?.data?.detail || e.message));
    } finally {
      setAnalysing(false);
    }
  };

  const createProject = async () => {
    if (!file || !analysis) return;
    const form = new FormData();
    form.append("file", file);
    form.append("title", title || file.name.replace(/\.[^/.]+$/, ""));
    form.append("user_id", USER_ID);
    form.append("max_duration_min", maxDuration);
    try {
      const { data } = await axios.post(`${API}/api/book/create_project`, form, { timeout: 120000 });
      await loadProjects();
      const proj = await axios.get(`${API}/api/book/project/${USER_ID}/${data.project_id}`);
      setActiveProject(proj.data);
    } catch(e) {
      alert("Failed to create project: " + (e?.response?.data?.detail || e.message));
    }
  };

  const generateScene = async (sceneIdx) => {
    if (!activeProject) return;
    if (!onUseCredit("book_scene", sceneCreditCost)) return;
    setSceneLoading(true);
    setSceneResult(null);
    setActiveScene(sceneIdx);
    try {
      const qualityMap = { economic: "budget", standard: "standard", premium: "premium" };
      const { data } = await axios.post(
        `${API}/api/book/generate_scene/${USER_ID}/${activeProject.project_id}/${sceneIdx}`,
        null,
        { params: { quality: qualityMap[movieQuality] || "standard" } }
      );
      setSceneJobId(data.job_id);
    } catch(e) {
      setSceneLoading(false);
      alert("Failed to start scene generation: " + (e?.response?.data?.detail || e.message));
    }
  };

  const approveScene = async () => {
    if (!activeProject || activeScene === null) return;
    try {
      await axios.post(
        `${API}/api/book/approve_scene/${USER_ID}/${activeProject.project_id}/${activeScene}`,
        {}, { params: { video_b64: sceneResult?.video_b64 || "" } }
      );
      const proj = await axios.get(`${API}/api/book/project/${USER_ID}/${activeProject.project_id}`);
      setActiveProject(proj.data);
      setSceneResult(null);
      // Auto-advance to next pending scene
      const nextIdx = (proj.data.scenes || []).findIndex((s, i) => i > activeScene && s.status === "pending");
      setActiveScene(nextIdx >= 0 ? nextIdx : null);
    } catch(e) {
      alert("Approve failed: " + (e?.response?.data?.detail || e.message));
    }
  };

  const rejectScene = async () => {
    if (!activeProject || activeScene === null) return;
    try {
      await axios.post(
        `${API}/api/book/reject_scene/${USER_ID}/${activeProject.project_id}/${activeScene}`
      );
      setSceneResult(null);
      // Reload project to get updated cost
      const proj = await axios.get(`${API}/api/book/project/${USER_ID}/${activeProject.project_id}`);
      setActiveProject(proj.data);
    } catch(e) {
      alert("Reject failed: " + (e?.response?.data?.detail || e.message));
    }
  };

  const statusColor = (s) => ({
    pending: "#6b7280", generating: "#F59E0B",
    awaiting_approval: "#00E5FF", approved: "#00C853", rejected: "#FF6B6B"
  }[s] || "#6b7280");

  return (
    <div>
      {!activeProject ? (
        <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 20 }}>
          <Card>
            <div style={{ fontSize: 13, color: "#6b7280", marginBottom: 16, lineHeight: 1.6 }}>
              Upload a book or story (.txt, .pdf, or .docx). The AI splits it into cinematic scenes,
              estimates cost per scene, and generates them one by one — you approve
              each before the next is made. Your progress is saved automatically.
            </div>
            <label style={labelStyle}>Book Title</label>
            <input value={title} onChange={e => setTitle(e.target.value)}
              placeholder="Leave blank to use filename"
              style={{ ...inputStyle, marginBottom: 12 }} />
            <label style={labelStyle}>Max Movie Duration (minutes)</label>
            <div style={{ display: "flex", gap: 8, marginBottom: 12, alignItems: "center" }}>
              <input type="range" min={30} max={240} value={maxDuration}
                onChange={e => setMaxDuration(+e.target.value)}
                style={{ flex: 1 }} />
              <span style={{ color: "#00E5FF", fontWeight: 700, minWidth: 48, fontSize: 13 }}>
                {maxDuration} min
              </span>
            </div>
            <div style={{ fontSize: 11, color: "#6b7280", marginBottom: 12 }}>
              AI will rank scenes by plot importance and exclude non-essential ones to fit this runtime.
              Set to 240 for no practical limit.
            </div>
            <label style={labelStyle}>Upload Book (.txt, .pdf, or .docx)</label>
            <input type="file" accept=".txt,.md,.pdf,.docx"
              onChange={e => { setFile(e.target.files[0]); setAnalysis(null); }}
              style={{ color: "#9ca3af", fontSize: 13, marginBottom: 16, display: "block" }} />
            <div style={{ background: "rgba(245,158,11,0.08)", border: "1px solid rgba(245,158,11,0.3)",
              borderRadius: 8, padding: "8px 12px", fontSize: 11, color: "#F59E0B", marginBottom: 10 }}>
              ⚠ Analysis costs ~$0.02 in OpenAI credits (one-time, before generation).
            </div>

            <QualityTierSelector tiers={MOVIE_SCENE_TIERS} selected={movieQuality}
              onSelect={setMovieQuality} />

            <PrimaryButton onClick={analyseBook} loading={analysing}
              disabled={!file} style={{ width: "100%", justifyContent: "center" }}>
              ⬡ Analyse Book
            </PrimaryButton>

            {analysis && (
              <motion.div initial={{ opacity: 0 }} animate={{ opacity: 1 }}
                style={{ marginTop: 20, padding: 16, background: "#0d0d18",
                  border: "1px solid #1e1e32", borderRadius: 10 }}>
                <div style={{ fontSize: 13, color: "#e8e8f0", marginBottom: 8, fontWeight: 700 }}>
                  Analysis Complete
                </div>
                {[
                  ["Scenes", analysis.total_scenes],
                  ["Est. Duration", `${analysis.total_duration_min} min`],
                  ["Included Scenes", analysis.total_scenes],
                  ["Excluded Scenes", analysis.excluded_scenes?.length || 0],
                  ["Analysis cost", `$${analysis.analysis_cost_usd || "0.02"} (charged)`],
                  ["Generation est.", `$${analysis.total_cost_usd}`],
                  ["Genre", analysis.narrative?.genre],
                  ["Tone", analysis.narrative?.tone],
                ].map(([k, v]) => (
                  <div key={k} style={{ display: "flex", justifyContent: "space-between",
                    fontSize: 12, color: "#9ca3af", marginBottom: 4 }}>
                    <span>{k}</span><span style={{ color: "#e8e8f0" }}>{v}</span>
                  </div>
                ))}
                {analysis.sizing?.warning && (
                  <div style={{ marginTop: 8, padding: 8, background: "rgba(245,158,11,0.1)",
                    border: "1px solid #F59E0B", borderRadius: 6, fontSize: 11, color: "#F59E0B" }}>
                    ⚠ {analysis.sizing.warning}
                  </div>
                )}
                <PrimaryButton onClick={createProject} style={{ width: "100%", justifyContent: "center", marginTop: 12 }}>
                  ▶ Create Movie Project
                </PrimaryButton>
              </motion.div>
            )}
          </Card>

          <Card>
            <div style={{ fontSize: 12, color: "#6b7280", textTransform: "uppercase",
              letterSpacing: "0.08em", marginBottom: 12, fontWeight: 700 }}>
              Your Projects
            </div>
            {projects.length === 0 ? (
              <div style={{ color: "#3a3a50", fontSize: 13 }}>No projects yet</div>
            ) : projects.map(p => (
              <motion.div key={p.project_id} whileHover={{ borderColor: "#6C63FF" }}
                onClick={async () => {
                  const proj = await axios.get(`${API}/api/book/project/${USER_ID}/${p.project_id}`);
                  setActiveProject(proj.data);
                }}
                style={{ background: "#0d0d18", border: "1px solid #1e1e32", borderRadius: 10,
                  padding: 12, marginBottom: 10, cursor: "pointer", transition: "border-color 0.2s" }}>
                <div style={{ fontWeight: 700, color: "#e8e8f0", fontSize: 13 }}>{p.title}</div>
                <div style={{ display: "flex", gap: 12, marginTop: 6 }}>
                  <span style={{ fontSize: 11, color: "#6b7280" }}>{p.total_scenes} scenes</span>
                  <span style={{ fontSize: 11, color: "#00C853" }}>{p.progress_pct}% done</span>
                  <span style={{ fontSize: 11, color: "#FF6B6B" }}>${p.cost_spent_usd.toFixed(2)} spent</span>
                </div>
                <div style={{ height: 3, background: "#1e1e32", borderRadius: 2, marginTop: 6 }}>
                  <div style={{ height: "100%", width: `${p.progress_pct}%`,
                    background: "linear-gradient(90deg, #6C63FF, #00E5FF)", borderRadius: 2 }} />
                </div>
              </motion.div>
            ))}
          </Card>
        </div>
      ) : (
        <div>
          <div style={{ display: "flex", alignItems: "center", gap: 12, marginBottom: 20 }}>
            <motion.button whileHover={{ scale: 1.02 }}
              onClick={() => { setActiveProject(null); loadProjects(); }}
              style={{ ...btnStyle }}>← Back</motion.button>
            <div>
              <div style={{ fontWeight: 800, fontSize: 18, color: "#e8e8f0" }}>{activeProject.title}</div>
              <div style={{ fontSize: 12, color: "#6b7280" }}>
                {activeProject.scenes?.filter(s => s.status === "approved").length || 0} / {activeProject.total_scenes} scenes approved
                · ${activeProject.cost_spent_usd?.toFixed(2)} spent of est. ${activeProject.cost_estimate_usd?.toFixed(2)}
              </div>
            </div>
          </div>

          <div style={{ display: "grid", gridTemplateColumns: "300px 1fr", gap: 20 }}>
            <div style={{ maxHeight: "70vh", overflowY: "auto" }}>
              {(activeProject.scenes || []).map((scene, i) => (
                <motion.div key={i} whileHover={{ borderColor: statusColor(scene.status) }}
                  onClick={() => setActiveScene(i)}
                  style={{ background: activeScene === i ? "#1a1a2e" : "#0d0d18",
                    border: `1px solid ${activeScene === i ? statusColor(scene.status) : "#1e1e32"}`,
                    borderRadius: 8, padding: 10, marginBottom: 8, cursor: "pointer",
                    transition: "all 0.15s" }}>
                  <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                    <span style={{ fontSize: 12, fontWeight: 700, color: "#e8e8f0" }}>
                      {i+1}. {scene.title}
                    </span>
                    <span style={{ fontSize: 10, color: statusColor(scene.status),
                      textTransform: "uppercase", letterSpacing: "0.06em" }}>
                      {scene.status}
                    </span>
                  </div>
                  <div style={{ fontSize: 10, color: "#6b7280", marginTop: 4 }}>
                    {scene.type} · {scene.estimated_duration_s}s · ${scene.estimated_cost_usd}
                  </div>
                </motion.div>
              ))}
            </div>

            <Card>
              {activeScene === null ? (
                <div style={{ height: 300, display: "flex", alignItems: "center",
                  justifyContent: "center", color: "#3a3a50", fontSize: 13 }}>
                  Select a scene to generate
                </div>
              ) : (
                <>
                  <div style={{ fontWeight: 700, color: "#e8e8f0", marginBottom: 4 }}>
                    Scene {activeScene+1}: {activeProject.scenes?.[activeScene]?.title}
                  </div>
                  <div style={{ fontSize: 12, color: "#6b7280", marginBottom: 16 }}>
                    {activeProject.scenes?.[activeScene]?.type} ·
                    {activeProject.scenes?.[activeScene]?.estimated_duration_s}s ·
                    est. ${activeProject.scenes?.[activeScene]?.estimated_cost_usd}
                  </div>

                  {sceneResult && (
                    <>
                      <video controls style={{ width: "100%", borderRadius: 8, marginBottom: 12 }}>
                        <source src={`data:video/mp4;base64,${sceneResult.video_b64}`} type="video/mp4"/>
                      </video>
                      {sceneResult.music_b64 && (
                        <div style={{ background: "#0d0d18", borderRadius: 8, padding: 10,
                          border: "1px solid rgba(108,99,255,0.3)", marginBottom: 12 }}>
                          <div style={{ fontSize: 10, color: "#6b7280", textTransform: "uppercase",
                            letterSpacing: "0.08em", marginBottom: 6 }}>Scene Soundtrack</div>
                          <audio controls style={{ width: "100%", accentColor: "#6C63FF" }}
                            src={`data:audio/mp3;base64,${sceneResult.music_b64}`} />
                        </div>
                      )}
                      {sceneResult.dialogue_count > 0 && (
                        <div style={{ background: "rgba(0,229,255,0.06)", border: "1px solid rgba(0,229,255,0.2)",
                          borderRadius: 8, padding: "6px 10px", fontSize: 11, color: "#00E5FF", marginBottom: 8 }}>
                          ✦ {sceneResult.dialogue_count} dialogue line{sceneResult.dialogue_count > 1 ? "s" : ""} protected verbatim
                          {sceneResult.dialogue_warning && (
                            <span style={{ color: "#F59E0B", marginLeft: 8 }}>⚠ {sceneResult.dialogue_warning}</span>
                          )}
                        </div>
                      )}
                      {sceneResult.voice_script && (
                        <div style={{ background: "#0d0d18", border: "1px solid #1e1e32",
                          borderRadius: 8, padding: 10, fontSize: 12, color: "#9ca3af", marginBottom: 12,
                          maxHeight: 200, overflowY: "auto" }}>
                          <div style={{ color: "#6b7280", fontSize: 10, textTransform: "uppercase",
                            letterSpacing: "0.08em", marginBottom: 4 }}>Voice script (dialogue preserved)</div>
                          <pre style={{ whiteSpace: "pre-wrap", fontFamily: "inherit", margin: 0 }}>{sceneResult.voice_script}</pre>
                        </div>
                      )}
                      <div style={{ display: "flex", gap: 10 }}>
                        <PrimaryButton onClick={approveScene} style={{ flex: 1, justifyContent: "center" }}>
                          ✓ Approve
                        </PrimaryButton>
                        <motion.button whileHover={{ scale: 1.02 }} onClick={rejectScene}
                          style={{ ...btnStyle, flex: 1, textAlign: "center",
                            borderColor: "#FF6B6B", color: "#FF6B6B" }}>
                          ✗ Reject (50% cost)
                        </motion.button>
                      </div>
                    </>
                  )}

                  {!sceneResult && activeProject.scenes?.[activeScene]?.status !== "approved" && (
                    <>
                      <CreditCostPreview credits={sceneCreditCost}
                        label={`Scene ${activeScene+1} · ${movieQuality}`} />
                      <PrimaryButton onClick={() => generateScene(activeScene)}
                        loading={sceneLoading && activeScene !== null}
                        style={{ width: "100%", justifyContent: "center" }}>
                        ▶ Generate Scene {activeScene+1} — {sceneCreditCost} credits
                      </PrimaryButton>
                    </>
                  )}

                  {activeProject.scenes?.[activeScene]?.status === "approved" && !sceneResult && (
                    <div style={{ padding: 16, background: "rgba(0,200,83,0.08)",
                      border: "1px solid #00C853", borderRadius: 10, textAlign: "center",
                      color: "#00C853", fontSize: 13 }}>
                      ✓ Scene approved
                    </div>
                  )}
                </>
              )}
            </Card>
          </div>
        </div>
      )}
    </div>
  );
}

const MANGA_WORKFLOW_LAYOUT = {
  start:                 { x: 20,   y: 210, w: 116, h: 54 },
  load_context:          { x: 150,  y: 210, w: 126, h: 54 },
  character_assets:      { x: 300,  y: 70,  w: 132, h: 58 },
  plan_cache:            { x: 300,  y: 210, w: 126, h: 58 },
  provider_router:       { x: 450,  y: 210, w: 132, h: 58 },
  chapter_comprehension: { x: 600,  y: 210, w: 132, h: 58 },
  sentence_units:        { x: 750,  y: 210, w: 126, h: 58 },
  spatial_ledger:        { x: 900,  y: 210, w: 126, h: 58 },
  panel_compile:         { x: 1050, y: 210, w: 126, h: 58 },
  dialogue_attribution:  { x: 1050, y: 60,  w: 136, h: 58 },
  panel_context:         { x: 1050, y: 135, w: 136, h: 58 },
  contract_gate:         { x: 750,  y: 310, w: 132, h: 58 },
  risk_scorer:           { x: 900,  y: 310, w: 126, h: 58 },
  planning_specialists:  { x: 1050, y: 310, w: 136, h: 58 },
  chapter_master_planner:{ x: 1200, y: 310, w: 146, h: 58 },
  wide_context_packet:   { x: 1200, y: 390, w: 146, h: 58 },
  deepseek_council:      { x: 1200, y: 470, w: 146, h: 58 },
  adjudicator_gate:      { x: 1050, y: 550, w: 136, h: 58 },
  deterministic_repairs: { x: 900,  y: 390, w: 136, h: 58 },
  semantic_qa:           { x: 750,  y: 550, w: 126, h: 58 },
  prompt_audit:          { x: 600,  y: 550, w: 126, h: 58 },
  cinematic_director:    { x: 750,  y: 390, w: 132, h: 58 },
  page_grouping:         { x: 600,  y: 390, w: 126, h: 58 },
  geometry_director:     { x: 450,  y: 390, w: 132, h: 58 },
  prompt_build:          { x: 300,  y: 390, w: 126, h: 58 },
  reference_select:      { x: 150,  y: 390, w: 126, h: 58 },
  image_render:          { x: 20,   y: 390, w: 132, h: 58 },
  continuity_check:      { x: 150,  y: 470, w: 132, h: 58 },
  panel_save:            { x: 20,   y: 470, w: 116, h: 58 },
  page_compose:          { x: 20,   y: 550, w: 116, h: 58 },
  sfx_planner:           { x: 300,  y: 470, w: 126, h: 58 },
  lettering:             { x: 450,  y: 470, w: 116, h: 58 },
  page_save:             { x: 600,  y: 470, w: 126, h: 58 },
  stream_results:        { x: 750,  y: 470, w: 126, h: 58 },
  finalise:              { x: 900,  y: 470, w: 126, h: 58 },
};

function MangaWorkflowDiagram({ job }) {
  const workflow = job?.workflow;
  if (!workflow?.nodes?.length) return null;

  const byId = Object.fromEntries(workflow.nodes.map(n => [n.id, n]));
  const visibleNodes = workflow.nodes.filter(n => MANGA_WORKFLOW_LAYOUT[n.id]);
  const fmtMs = (ms) => {
    if (ms == null) return "waiting";
    if (ms < 1000) return `${ms}ms`;
    if (ms < 60000) return `${(ms / 1000).toFixed(ms < 10000 ? 1 : 0)}s`;
    return `${Math.floor(ms / 60000)}m ${Math.round((ms % 60000) / 1000)}s`;
  };
  const colors = {
    pending: "#384055",
    running: "#00E5FF",
    done: "#00C853",
    failed: "#FF6B6B",
    skipped: "#F59E0B",
  };
  const metricText = (metrics = {}) => {
    const preferred = [
      "estimated_cost_usd",
      "input_tokens_est",
      "output_tokens_est",
      "cache",
      "cache_hit",
      "escalation_reason",
      "semantic_failures",
      "dialogue_failures",
      "location_failures",
      "contradictions",
      "repaired_panels",
      "escalated_panels",
      "planning_profile",
    ];
    const seen = new Set(["model", "provider"]);
    const parts = [];
    preferred.forEach((key) => {
      const value = metrics[key];
      if (value !== undefined && value !== null && value !== "") {
        seen.add(key);
        const rendered = key === "estimated_cost_usd" ? `$${Number(value).toFixed(4)}` : String(value).slice(0, 18);
        parts.push(`${key.replace(/_/g, " ")} ${rendered}`);
      }
    });
    Object.entries(metrics).some(([key, value]) => {
      if (parts.length >= 3) return true;
      if (seen.has(key) || value === undefined || value === null || value === "") return false;
      parts.push(`${key.replace(/_/g, " ")} ${String(value).slice(0, 18)}`);
      return false;
    });
    return parts.slice(0, 3).join(" · ");
  };
  const center = (id, side = "right") => {
    const box = MANGA_WORKFLOW_LAYOUT[id];
    if (!box) return { x: 0, y: 0 };
    if (side === "left") return { x: box.x, y: box.y + box.h / 2 };
    if (side === "top") return { x: box.x + box.w / 2, y: box.y };
    if (side === "bottom") return { x: box.x + box.w / 2, y: box.y + box.h };
    return { x: box.x + box.w, y: box.y + box.h / 2 };
  };
  const linePoints = (edge) => {
    const a = MANGA_WORKFLOW_LAYOUT[edge.from];
    const b = MANGA_WORKFLOW_LAYOUT[edge.to];
    if (!a || !b) return null;
    const horizontal = Math.abs((a.x + a.w / 2) - (b.x + b.w / 2)) >= Math.abs((a.y + a.h / 2) - (b.y + b.h / 2));
    if (horizontal && a.x < b.x) return [center(edge.from, "right"), center(edge.to, "left")];
    if (horizontal) return [center(edge.from, "left"), center(edge.to, "right")];
    if (a.y < b.y) return [center(edge.from, "bottom"), center(edge.to, "top")];
    return [center(edge.from, "top"), center(edge.to, "bottom")];
  };
  const slowest = visibleNodes
    .filter(n => typeof n.duration_ms === "number" && n.duration_ms > 0)
    .sort((a, b) => b.duration_ms - a.duration_ms)
    .slice(0, 4);

  return (
    <div style={{ marginTop: 12, paddingTop: 12, borderTop: "1px solid rgba(0,229,255,0.16)" }}>
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "baseline", marginBottom: 8 }}>
        <div style={{ fontSize: 11, color: "#e8e8f0", fontWeight: 800, textTransform: "uppercase", letterSpacing: "0.06em" }}>
          Manga workflow
        </div>
        <div style={{ fontSize: 10, color: "#6b7280" }}>
          {job?.done_panels || 0}/{job?.total_panels || 0} panels · {job?.done_pages || 0}/{job?.total_pages || 0} pages
        </div>
      </div>
      <div style={{ overflowX: "auto", paddingBottom: 4 }}>
        <div style={{ width: 1368, height: 630, position: "relative" }}>
          <svg width="1368" height="630" style={{ position: "absolute", inset: 0, pointerEvents: "none" }}>
            {(workflow.edges || []).map((edge, idx) => {
              const pts = linePoints(edge);
              if (!pts) return null;
              const from = byId[edge.from] || {};
              const to = byId[edge.to] || {};
              const active = ["running", "done"].includes(from.status) && to.status !== "pending";
              const done = from.status === "done" && ["done", "running", "skipped"].includes(to.status);
              return (
                <motion.line
                  key={`${edge.from}-${edge.to}-${idx}`}
                  x1={pts[0].x} y1={pts[0].y} x2={pts[1].x} y2={pts[1].y}
                  stroke={done ? "#00C853" : active ? "#00E5FF" : "#2a2a40"}
                  strokeWidth={active ? 2 : 1}
                  strokeLinecap="round"
                  strokeDasharray={to.status === "running" ? "5 5" : "0"}
                  animate={{ opacity: active ? 0.95 : 0.32 }}
                  transition={{ duration: 0.25 }}
                />
              );
            })}
          </svg>
          {visibleNodes.map(node => {
            const box = MANGA_WORKFLOW_LAYOUT[node.id];
            const color = colors[node.status] || colors.pending;
            const isCurrent = workflow.current === node.id || node.status === "running";
            return (
              <motion.div
                key={node.id}
                title={node.detail}
                animate={{
                  borderColor: color,
                  boxShadow: isCurrent ? `0 0 18px ${color}30` : "0 0 0 rgba(0,0,0,0)",
                }}
                style={{
                  position: "absolute",
                  left: box.x,
                  top: box.y,
                  width: box.w,
                  minHeight: box.h,
                  boxSizing: "border-box",
                  background: node.status === "pending" ? "#0d0d18" : `${color}10`,
                  border: "1px solid",
                  borderRadius: 8,
                  padding: "7px 8px",
                  overflow: "hidden",
                }}
              >
                <div style={{ display: "flex", justifyContent: "space-between", gap: 6, marginBottom: 3 }}>
                  <span style={{ fontSize: 8, color: "#6b7280", textTransform: "uppercase", fontWeight: 800 }}>
                    {node.group}
                  </span>
                  <span style={{ fontSize: 8, color, textTransform: "uppercase", fontWeight: 800 }}>
                    {node.status}
                  </span>
                </div>
                <div style={{ fontSize: 11, lineHeight: 1.15, color: "#e8e8f0", fontWeight: 800, marginBottom: 3 }}>
                  {node.label}
                </div>
                <div style={{ fontSize: 9, lineHeight: 1.25, color: "#7b8195" }}>
                  {fmtMs(node.duration_ms)}
                </div>
                {metricText(node.metrics) && (
                  <div style={{ fontSize: 8, lineHeight: 1.25, color: "#9ca3af", marginTop: 3 }}>
                    {metricText(node.metrics)}
                  </div>
                )}
              </motion.div>
            );
          })}
        </div>
      </div>
      {slowest.length > 0 && (
        <div style={{ display: "grid", gridTemplateColumns: "repeat(4, minmax(0, 1fr))", gap: 6, marginTop: 8 }}>
          {slowest.map(n => (
            <div key={n.id} style={{ background: "#0d0d18", border: "1px solid #1e1e32", borderRadius: 6, padding: "6px 8px" }}>
              <div style={{ fontSize: 9, color: "#6b7280", textTransform: "uppercase", fontWeight: 800 }}>Slow path</div>
              <div style={{ fontSize: 10, color: "#e8e8f0", fontWeight: 700 }}>{n.label}</div>
              <div style={{ fontSize: 10, color: "#00E5FF" }}>{fmtMs(n.duration_ms)}</div>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

function MangaTab({ onUseCredit }) {
  const USER_ID = "default_user";

  // ── State ───────────────────────────────────────────────────────────────────
  const [file,          setFile]          = useState(null);
  const [title,         setTitle]         = useState("");
  const [style,         setStyle]         = useState("manga");   // manga | manhwa | comic_book | childrens_book
  const [tier,          setTier]          = useState("standard");
  const [colorMode,     setColorMode]     = useState("color");   // color | bw
  const [planningProfile, setPlanningProfile] = useState("balanced");
  const [planningBudgetUsd, setPlanningBudgetUsd] = useState("0.75");
  const [analysing,     setAnalysing]     = useState(false);
  const [analysis,      setAnalysis]      = useState(null);
  const [creating,      setCreating]      = useState(false);
  const [projects,      setProjects]      = useState([]);
  const [activeProject, setActiveProject] = useState(null);
  const [activeChapter, setActiveChapter] = useState(null);
  const [chapterJobId,  setChapterJobId]  = useState(null);
  const [chapterJob,    setChapterJob]    = useState(null);
  const [chapterLoading,setChapterLoading]= useState(false);
  const [chapterResult, setChapterResult] = useState(null);
  const [viewPage,      setViewPage]      = useState(0);
  const [jobPhase,      setJobPhase]      = useState("");
  const [charCustomize, setCharCustomize] = useState(null);  // {name: {vague_fields, current, overrides}}
  const [customizing,   setCustomizing]   = useState(false);
  const [customizeProjectId, setCustomizeProjectId] = useState(null);
  const [showAllChars, setShowAllChars] = useState(false);
  const [letteringEditor, setLetteringEditor] = useState(null);
  const [selectedLetteringItem, setSelectedLetteringItem] = useState(null);
  const [letteringSaving, setLetteringSaving] = useState(false);
  const [editorTool, setEditorTool] = useState("text");
  const [selectedLayoutPanel, setSelectedLayoutPanel] = useState(null);
  const [editorWarnings, setEditorWarnings] = useState([]);
  const [editorDrag, setEditorDrag] = useState(null);
  const [panelReview, setPanelReview] = useState(null);
  const [selectedRepairPanel, setSelectedRepairPanel] = useState(null);
  const [panelRepairType, setPanelRepairType] = useState("wrong_character");
  const [panelRepairText, setPanelRepairText] = useState("");
  const [panelRepairQuality, setPanelRepairQuality] = useState("default");
  const [panelRepairSaving, setPanelRepairSaving] = useState(false);
  const deepLinkHandledRef = useRef(false);
  const autoOpenLetteringRef = useRef(false);
  const editorSurfaceRef = useRef(null);

  // Credit cost per chapter: computed from tier pricing and panel count
  const tierBase = MANGA_TIERS.find(t => t.quality === tier)?.credits || 120;
  const _panelCostUsd = { budget: 0.006, standard: 0.034, premium: 0.211 };
  const _costPerPanel = _panelCostUsd[tier] || 0.034;

  // During project view: estimate from chapter word count
  // During analysis view: use analysis data
  // Fallback: tier base credits
  let creditCost = tierBase;
  if (activeProject && activeChapter != null) {
    const ch = (activeProject.chapters || [])[activeChapter];
    if (ch?.word_count) {
      const ppp = activeProject.style === "manhwa" ? 35 : activeProject.style === "childrens_book" ? 25 : 40;
      const estPanels = Math.max(12, Math.ceil(ch.word_count / ppp));
      creditCost = Math.max(1, Math.round(estPanels * _costPerPanel * 100));
    } else if (ch?.planned_panels) {
      creditCost = Math.max(1, Math.round(ch.planned_panels * _costPerPanel * 100));
    }
  } else if (analysis?.credits && analysis?.total_chapters) {
    creditCost = Math.max(1, Math.round(analysis.credits / analysis.total_chapters));
  }

  // ── Load projects on mount ──────────────────────────────────────────────────
  useEffect(() => { loadProjects(); }, []);

  useEffect(() => {
    if (deepLinkHandledRef.current) return;
    const params = new URLSearchParams(window.location.search);
    const projectId = params.get("mangaProject");
    if (!projectId) return;
    deepLinkHandledRef.current = true;

    const chapterIdx = Math.max(0, Number(params.get("mangaChapter") || 0));
    const openPreview = params.get("mangaPreview") === "1";
    const openLettering = params.get("mangaLettering") === "1";
    const editorMode = params.get("mangaEditor");
    const previewPages = Math.max(1, Number(params.get("mangaPages") || 3));

    (async () => {
      try {
        const proj = await axios.get(`${API}/api/manga/project/${USER_ID}/${projectId}`);
        setActiveProject(proj.data);
        setActiveChapter(chapterIdx);
        setChapterResult(null);
        setChapterJob(null);
        setLetteringEditor(null);
        setSelectedLetteringItem(null);
        setSelectedLayoutPanel(null);
        setPanelReview(null);
        setSelectedRepairPanel(null);
        setViewPage(0);

        if (editorMode || openLettering) {
          await openChapterEditor(chapterIdx, editorMode === "panel" ? "panel" : "text", proj.data);
        } else if (openPreview) {
          setChapterLoading(true);
          setJobPhase("Starting fast storyboard preview...");
          autoOpenLetteringRef.current = false;
          const { data } = await axios.post(
            `${API}/api/manga/preview_chapter/${USER_ID}/${projectId}/${chapterIdx}`,
            null,
            {
              params: {
                pages: previewPages,
                start_page: 1,
                use_cached_plan: true,
                planning_profile: "preview",
                planning_budget_usd: planningBudgetUsd ? Number(planningBudgetUsd) : undefined,
              },
            }
          );
          setChapterJobId(data.job_id);
        }
      } catch (e) {
        alert("Could not open manga editor link: " + (e?.response?.data?.detail || e.message));
      }
    })();
  }, []);

  const loadProjects = async () => {
    try {
      const { data } = await axios.get(`${API}/api/manga/projects/${USER_ID}`);
      setProjects(Array.isArray(data) ? data : []);
    } catch {}
  };

  // ── Poll job ────────────────────────────────────────────────────────────────
  usePollJob(
    chapterJobId,
    (res, err, jobData) => {
      setChapterLoading(false);
      setChapterJobId(null);
      if (jobData) setChapterJob(jobData);
      if (res?.pages?.length > 0) {
        setChapterResult(res);
        setViewPage(0);
      }
      if (err) {
        const pageCount = res?.pages?.length || 0;
        if (pageCount > 0) {
          alert(`Generation stopped after ${pageCount} pages (error on next panel).\nCompleted pages are shown below.\n\nError: ${String(err).slice(0, 150)}`);
        } else {
          alert("Chapter generation failed:\n" + String(err).slice(0, 300));
        }
      }
      if (activeProject) {
        axios.get(`${API}/api/manga/project/${USER_ID}/${activeProject.project_id}`)
          .then(r => setActiveProject(r.data)).catch(() => {});
      }
    },
    (_pct, partialResults, jobData) => {
      if (jobData) setChapterJob(jobData);
      // Show live phase + stream pages as they arrive
      if (jobData?.phase || partialResults?.phase) setJobPhase(jobData?.phase || partialResults.phase);
      if (partialResults?.pages?.length > 0 && partialResults.streaming) {
        setChapterResult(prev => {
          // Only update if we have new pages
          if (!prev || (partialResults.done_pages || 0) > (prev.done_pages || 0)) {
            return partialResults;
          }
          // Still update progress counters even if no new page
          return { ...prev, done_panels: partialResults.done_panels, phase: partialResults.phase };
        });
      }
    }
  );

  // ── Analyse ─────────────────────────────────────────────────────────────────
  const analyseBook = async () => {
    if (!file) return;
    setAnalysing(true);
    setAnalysis(null);
    const form = new FormData();
    form.append("file",  file);
    form.append("title", title || file.name.replace(/\.[^/.]+$/, ""));
    form.append("style", style);
    form.append("tier",  tier);
    form.append("color_mode", colorMode);
    try {
      const { data } = await axios.post(`${API}/api/manga/analyse`, form);
      setAnalysis(data);
    } catch(e) {
      alert("Analysis failed: " + (e?.response?.data?.detail || e.message));
    } finally {
      setAnalysing(false);
    }
  };

  // ── Create project ───────────────────────────────────────────────────────────
  const createProject = async () => {
    if (!file || !analysis) return;
    setCreating(true);
    const form = new FormData();
    form.append("file",    file);
    form.append("title",   title || file.name.replace(/\.[^/.]+$/, ""));
    form.append("user_id", USER_ID);
    form.append("style",   style);
    form.append("tier",    tier);
    form.append("color_mode", colorMode);
    try {
      const { data } = await axios.post(`${API}/api/manga/create_project`, form);

      // Always show character customization screen after project creation
      const needsCustom = data.characters_needing_customization || {};
      if (Object.keys(needsCustom).length > 0) {
        const customState = {};
        for (const [name, info] of Object.entries(needsCustom)) {
          customState[name] = {
            presence: info.presence || "active",
            vague_fields: info.vague_fields || [],
            based_on: info.based_on || null,
            aliases: info.aliases || [],
            current: info.current || {},
            generate_sheet: info.generate_sheet !== false,
            overrides: {},
            photo: null,
            photoName: null,
          };
        }
        setCharCustomize(customState);
        setShowAllChars(false);
        setCustomizeProjectId(data.project_id);
        setCreating(false);
        return;
      }

      await loadProjects();
      const proj = await axios.get(`${API}/api/manga/project/${USER_ID}/${data.project_id}`);
      setActiveProject(proj.data);
      setAnalysis(null);
      setFile(null);
    } catch(e) {
      alert("Failed to create project: " + (e?.response?.data?.detail || e.message));
    } finally {
      setCreating(false);
    }
  };

  // ── Submit character customizations ─────────────────────────────────────────
  const submitCustomizations = async () => {
    if (!customizeProjectId) return;
    setCustomizing(true);
    try {
      const editingExistingProject = activeProject?.project_id === customizeProjectId;
      if (charCustomize) {
        // Step 1: Submit text overrides (no sheets generated)
        const payload = {};
        for (const [name, info] of Object.entries(charCustomize)) {
          const filled = {};
          for (const [field, value] of Object.entries(info.overrides || {})) {
            if (value && value.trim()) filled[field] = value.trim();
          }
          if (Object.keys(filled).length > 0) payload[name] = filled;
        }
        if (Object.keys(payload).length > 0) {
          await axios.post(
            `${API}/api/manga/customize_characters/${USER_ID}/${customizeProjectId}`,
            payload
          );
        }

        // Step 2: Upload face photos (these generate individual sheets)
        const photosUploaded = new Set();
        for (const [name, info] of Object.entries(charCustomize)) {
          if (info.photo) {
            const form = new FormData();
            form.append("file", info.photo);
            try {
              await axios.post(
                `${API}/api/manga/upload_face/${USER_ID}/${customizeProjectId}/${encodeURIComponent(name)}`,
                form
              );
              photosUploaded.add(name);
            } catch(e) {
              console.warn(`Face upload failed for ${name}:`, e.message);
            }
          }
        }

        // Step 3: Generate sheets for ALL selected characters that don't have photo uploads
        // This is the SINGLE sheet generation pass
        const needSheets = Object.entries(charCustomize)
          .filter(([name, info]) => info.generate_sheet && !photosUploaded.has(name))
          .map(([name]) => name);
        if (needSheets.length > 0) {
          try {
            await axios.post(
              `${API}/api/manga/generate_sheets/${USER_ID}/${customizeProjectId}`,
              needSheets
            );
          } catch(e) {
            console.warn("Sheet generation failed:", e.message);
          }
        }
      }

      await loadProjects();
      const proj = await axios.get(`${API}/api/manga/project/${USER_ID}/${customizeProjectId}`);
      setActiveProject(proj.data);

      if (editingExistingProject && activeChapter != null) {
        const rerender = confirm(
          "Character sheets updated.\n\nRegenerate the current chapter now to apply the new references?"
        );
        if (rerender) {
          await generateChapter(activeChapter);
        }
      }

      setCharCustomize(null);
      setCustomizeProjectId(null);
      setAnalysis(null);
      setFile(null);
    } catch(e) {
      alert("Customization failed: " + (e?.response?.data?.detail || e.message));
    } finally {
      setCustomizing(false);
    }
  };

  // ── Generate chapter ─────────────────────────────────────────────────────────
  const generateChapter = async (chapterIdx) => {
    if (!activeProject) return;
    if (!onUseCredit("manga_chapter", creditCost)) return;
    setChapterLoading(true);
    setChapterResult(null);
    setChapterJob(null);
    setLetteringEditor(null);
    setSelectedLetteringItem(null);
    setSelectedLayoutPanel(null);
    setPanelReview(null);
    setSelectedRepairPanel(null);
    setActiveChapter(chapterIdx);
    setJobPhase("Submitting…");
    try {
      const { data } = await axios.post(
        `${API}/api/manga/generate_chapter/${USER_ID}/${activeProject.project_id}/${chapterIdx}`,
        null,
        {
          params: {
            planning_profile: planningProfile,
            planning_budget_usd: planningBudgetUsd ? Number(planningBudgetUsd) : undefined,
          },
        }
      );
      setChapterJobId(data.job_id);
    } catch(e) {
      setChapterLoading(false);
      alert("Failed to start generation: " + (e?.response?.data?.detail || e.message));
    }
  };

  const previewChapter = async (chapterIdx, useCachedPlan = true) => {
    if (!activeProject) return;
    setChapterLoading(true);
    setChapterResult(null);
    setChapterJob(null);
    setLetteringEditor(null);
    setSelectedLetteringItem(null);
    setSelectedLayoutPanel(null);
    setPanelReview(null);
    setSelectedRepairPanel(null);
    setActiveChapter(chapterIdx);
    setJobPhase(useCachedPlan ? "Starting fast storyboard preview..." : "Starting fresh planning preview...");
    try {
      const { data } = await axios.post(
        `${API}/api/manga/preview_chapter/${USER_ID}/${activeProject.project_id}/${chapterIdx}`,
        null,
        {
          params: {
            pages: 3,
            start_page: 1,
            use_cached_plan: useCachedPlan,
            planning_profile: useCachedPlan ? "preview" : planningProfile,
            planning_budget_usd: planningBudgetUsd ? Number(planningBudgetUsd) : undefined,
          },
        }
      );
      setChapterJobId(data.job_id);
    } catch(e) {
      setChapterLoading(false);
      alert("Failed to start preview: " + (e?.response?.data?.detail || e.message));
    }
  };

  const regenerateChapter = async (chapterIdx) => {
    if (!activeProject) return;
    const ok = confirm(
      "Regenerate this chapter?\n\nThis will replace current generated pages/panels for this chapter, but keep your character bible and character sheets."
    );
    if (!ok) return;
    await generateChapter(chapterIdx);
  };

  const openCharacterSheetEditor = () => {
    if (!activeProject?.project_id) return;
    const chars = activeProject?.character_bible?.characters || {};
    const customState = {};
    for (const [name, info] of Object.entries(chars)) {
      customState[name] = {
        presence: info.presence || "active",
        vague_fields: info.vague_fields || [],
        based_on: info.based_on || null,
        aliases: info.aliases || [],
        current: {
          hair: info.hair || "",
          eyes: info.eyes || "",
          build: info.build || "",
          skin: info.skin || "",
          signature_outfit: info.signature_outfit || "",
          distinctive_features: info.distinctive_features || "",
          age_appearance: info.age_appearance || "",
          gender_presentation: info.gender_presentation || "",
        },
        generate_sheet: false,
        overrides: {},
        photo: null,
        photoName: null,
      };
    }
    setCharCustomize(customState);
    setCustomizeProjectId(activeProject.project_id);
    setShowAllChars(false);
  };

  // ── Delete project ───────────────────────────────────────────────────────────
  const deleteProject = async (projectId) => {
    if (!confirm("Delete this manga project? This cannot be undone.")) return;
    try {
      await axios.delete(`${API}/api/manga/project/${USER_ID}/${projectId}`);
      if (activeProject?.project_id === projectId) setActiveProject(null);
      await loadProjects();
    } catch {}
  };

  // ── Helpers ──────────────────────────────────────────────────────────────────
  const chapterStatusColor = (s) => ({
    pending:      "#6b7280",
    planning:     "#F59E0B",
    generating:   "#00E5FF",
    compositing:  "#6C63FF",
    completed:    "#00C853",
    failed:       "#FF6B6B",
  }[s] || "#6b7280");

  const clamp01 = (n) => Math.max(0, Math.min(1, Number(n) || 0));
  const letteringKey = (item) => `${item?.panel_id || ""}:${item?.kind || ""}:${item?.index ?? "caption"}`;
  const currentLetteringPage = () => {
    const pgNo = chapterResult?.pages?.[viewPage]?.page_number;
    return (letteringEditor?.pages || []).find(p => p.page_number === pgNo);
  };
  const currentPanelReviewPage = () => {
    const pgNo = chapterResult?.pages?.[viewPage]?.page_number;
    return (panelReview?.pages || []).find(p => p.page_number === pgNo);
  };
  const selectedLetteringData = () => {
    const page = currentLetteringPage();
    if (!page || !selectedLetteringItem) return null;
    for (const panel of page.panels || []) {
      const found = (panel.items || []).find(item => letteringKey(item) === letteringKey(selectedLetteringItem));
      if (found) return { page, panel, item: found };
    }
    return null;
  };
  const selectedRepairData = () => {
    const page = currentPanelReviewPage();
    if (!page || !selectedRepairPanel) return null;
    const panel = (page.panels || []).find(p => p.panel_id === selectedRepairPanel);
    return panel ? { page, panel } : null;
  };
  const selectedLayoutData = () => {
    const page = currentLetteringPage();
    if (!page || !selectedLayoutPanel) return null;
    const panel = (page.panels || []).find(p => p.panel_id === selectedLayoutPanel);
    return panel ? { page, panel } : null;
  };
  const editorPageUsesRawPanels = (page = currentLetteringPage()) =>
    !!letteringEditor && !!page && (page.panels || []).some(panel => !!panel.art_b64 || !!panel.art_url);
  const selectLetteringItem = (item) => {
    if (!item) return;
    setSelectedLetteringItem({ panel_id: item.panel_id, kind: item.kind, index: item.index });
    if (item.panel_id) setSelectedLayoutPanel(item.panel_id);
  };
  const autoFitLetteringRect = (item, text, rect = {}) => {
    const clean = String(text || "").replace(/\s+/g, " ").trim();
    const words = clean ? clean.split(" ") : [];
    const longest = words.reduce((m, w) => Math.max(m, w.length), 0);
    const current = {
      x: Number(rect.x) || 0,
      y: Number(rect.y) || 0,
      w: Math.max(0.04, Number(rect.w) || 0.2),
      h: Math.max(0.04, Number(rect.h) || 0.1),
    };
    if (!clean) return current;

    const isCaption = item?.kind === "caption";
    const isDialog = item?.kind === "dialog";
    const maxW = isCaption ? 0.92 : 0.82;
    const minW = isCaption ? 0.34 : 0.24;
    const charWidth = isCaption ? 0.016 : 0.020;
    let desiredW = Math.max(current.w, minW, Math.min(maxW, 0.16 + Math.min(34, longest) * charWidth));
    if (clean.length > 42) desiredW = Math.max(desiredW, isCaption ? 0.64 : 0.54);
    if (clean.length > 82) desiredW = Math.max(desiredW, isCaption ? 0.78 : 0.68);
    desiredW = Math.min(maxW, desiredW);

    const charsPerLine = Math.max(isCaption ? 22 : 13, Math.floor(desiredW / (isCaption ? 0.026 : 0.035)));
    const lines = Math.max(
      1,
      Math.ceil(clean.length / charsPerLine),
      Math.ceil(longest / Math.max(1, charsPerLine)),
    );
    const lineH = isCaption ? 0.044 : 0.052;
    const desiredH = Math.min(0.82, Math.max(current.h, isDialog ? 0.14 : 0.09, 0.055 + lines * lineH));
    return {
      x: Math.max(0, Math.min(current.x, 1 - desiredW)),
      y: Math.max(0, Math.min(current.y, 1 - desiredH)),
      w: desiredW,
      h: desiredH,
    };
  };
  const promptAuditBlockers = () => {
    const audit = chapterResult?.prompt_audit || chapterJob?.prompt_audit || {};
    const blockers = audit.render_blockers || [];
    if (Array.isArray(blockers)) return blockers;
    return [];
  };

  const openChapterEditor = async (chapterIdx = activeChapter, mode = "text", projectOverride = null) => {
    const project = projectOverride || activeProject;
    if (!project || chapterIdx == null) return;
    setChapterLoading(true);
    setJobPhase("Opening final page editor...");
    try {
      const { data } = await axios.get(`${API}/api/manga/chapter_editor/${USER_ID}/${project.project_id}/${chapterIdx}`);
      const pages = Array.isArray(data.pages) ? data.pages : [];
      setChapterResult({
        chapter_number: data.chapter_number,
        chapter_title: data.chapter_title || "",
        total_panels: data.total_panels || 0,
        total_pages: pages.length,
        chapter_total_pages: data.chapter_total_pages,
        pages,
        streaming: false,
        final_editor: true,
        preview_mode: null,
        warnings: data.warnings || [],
      });
      setLetteringEditor(data);
      setEditorWarnings(data.warnings || []);
      setEditorTool(mode);
      setActiveChapter(chapterIdx);
      setViewPage(0);
      const pgNo = pages?.[0]?.page_number;
      const page = (data.pages || []).find(p => p.page_number === pgNo) || data.pages?.[0];
      const firstPanel = page?.panels?.find(p => (p.items || []).length > 0);
      setSelectedLetteringItem(firstPanel?.items?.[0] || null);
      setSelectedLayoutPanel(page?.panels?.[0]?.panel_id || null);
      if (panelReview) {
        setPanelReview(null);
        setSelectedRepairPanel(null);
      }
    } catch(e) {
      alert("Could not open final page editor: " + (e?.response?.data?.detail || e.message));
    } finally {
      setChapterLoading(false);
    }
  };

  const openLetteringEditor = async () => {
    await openChapterEditor(activeChapter, "text");
  };

  useEffect(() => {
    if (!autoOpenLetteringRef.current || letteringEditor || !chapterResult?.pages?.length) return;
    autoOpenLetteringRef.current = false;
    openLetteringEditor();
  }, [chapterResult, letteringEditor]);

  const openPanelRepair = async () => {
    if (!activeProject || activeChapter == null) return;
    try {
      const { data } = await axios.get(`${API}/api/manga/panel_review/${USER_ID}/${activeProject.project_id}/${activeChapter}`);
      setPanelReview(data);
      const pgNo = chapterResult?.pages?.[viewPage]?.page_number;
      const page = (data.pages || []).find(p => p.page_number === pgNo) || data.pages?.[0];
      setSelectedRepairPanel(page?.panels?.[0]?.panel_id || null);
      setPanelRepairText("");
      if (letteringEditor) setLetteringEditor(null);
    } catch(e) {
      alert("Could not open panel repair: " + (e?.response?.data?.detail || e.message));
    }
  };

  const updateLetteringItem = (patch, targetItem = selectedLetteringItem) => {
    if (!targetItem) return;
    setLetteringEditor(prev => {
      if (!prev) return prev;
      const next = JSON.parse(JSON.stringify(prev));
      let updatedItem = null;
      for (const page of next.pages || []) {
        for (const panel of page.panels || []) {
          for (const item of panel.items || []) {
            if (letteringKey(item) === letteringKey(targetItem)) {
              if (patch.rect) item.rect = { ...item.rect, ...patch.rect };
              if (patch.bubble) item.rect = { ...item.rect, ...patch.bubble };
              if (patch.box) item.rect = { ...item.rect, ...patch.box };
              if (patch.text !== undefined) {
                item.text = patch.text;
                if (patch.autoFit !== false) {
                  item.rect = autoFitLetteringRect(item, item.text, item.rect);
                }
              }
              if (patch.hidden !== undefined) item.hidden = patch.hidden;
              if (patch.tail) item.tail = { ...(item.tail || {}), ...patch.tail };
              if (patch.rotation !== undefined) item.rotation = patch.rotation;
              if (patch.scale !== undefined) item.scale = patch.scale;
              item.rect.x = clamp01(item.rect.x);
              item.rect.y = clamp01(item.rect.y);
              item.rect.w = Math.max(0.04, Math.min(1 - item.rect.x, Number(item.rect.w) || 0.1));
              item.rect.h = Math.max(0.04, Math.min(1 - item.rect.y, Number(item.rect.h) || 0.1));
              if (item.tail) {
                item.tail.targetX = clamp01(item.tail.targetX);
                item.tail.targetY = clamp01(item.tail.targetY);
              }
              updatedItem = item;
            }
          }
        }
      }
      if (updatedItem) {
        next.overrides = next.overrides || { version: 1, panels: {} };
        next.overrides.panels = next.overrides.panels || {};
        const pid = updatedItem.panel_id;
        next.overrides.panels[pid] = next.overrides.panels[pid] || {};
        const base = {
          text: updatedItem.text,
          hidden: !!updatedItem.hidden,
        };
        if (updatedItem.kind === "caption") {
          next.overrides.panels[pid].caption = {
            ...base,
            box: { ...updatedItem.rect },
          };
        } else {
          const listKey = updatedItem.kind === "sfx" ? "sfx" : "dialog";
          const list = Array.isArray(next.overrides.panels[pid][listKey])
            ? next.overrides.panels[pid][listKey]
            : [];
          const idx = list.findIndex(x => Number(x.index) === Number(updatedItem.index));
          const value = { ...base, index: updatedItem.index };
          if (updatedItem.kind === "dialog") {
            value.bubble = { ...updatedItem.rect };
            const tail = { ...(updatedItem.tail || {}) };
            if (tail.targetX !== undefined) tail.x = tail.targetX;
            if (tail.targetY !== undefined) tail.y = tail.targetY;
            delete tail.baseX;
            delete tail.baseY;
            delete tail.base_x;
            delete tail.base_y;
            value.tail = tail;
          } else {
            value.box = { ...updatedItem.rect };
          }
          if (updatedItem.rotation !== undefined) value.rotation = Number(updatedItem.rotation) || 0;
          if (updatedItem.scale !== undefined) value.scale = Number(updatedItem.scale) || 1;
          if (idx >= 0) list[idx] = value; else list.push(value);
          next.overrides.panels[pid][listKey] = list;
        }
        setSelectedLetteringItem({ panel_id: updatedItem.panel_id, kind: updatedItem.kind, index: updatedItem.index });
      }
      return next;
    });
  };

  const nudgeLetteringItem = (dx, dy, dw = 0, dh = 0) => {
    const data = selectedLetteringData();
    if (!data) return;
    if (editorTool === "tail" && data.item.kind === "dialog") {
      const tail = data.item.tail || { targetX: 0.5, targetY: 0.45 };
      updateLetteringItem({
        tail: {
          targetX: (Number(tail.targetX) || 0.5) + dx,
          targetY: (Number(tail.targetY) || 0.45) + dy,
        },
      });
      return;
    }
    const r = data.item.rect || {};
    updateLetteringItem({
      rect: {
        x: (Number(r.x) || 0) + dx,
        y: (Number(r.y) || 0) + dy,
        w: (Number(r.w) || 0.1) + dw,
        h: (Number(r.h) || 0.1) + dh,
      },
    });
  };

  const updatePanelSlot = (patch, targetPanelId = selectedLayoutPanel) => {
    if (!targetPanelId) return;
    setLetteringEditor(prev => {
      if (!prev) return prev;
      const next = JSON.parse(JSON.stringify(prev));
      let updated = null;
      for (const page of next.pages || []) {
        for (const panel of page.panels || []) {
          if (panel.panel_id === targetPanelId) {
            panel.slot = { ...(panel.slot || { x: 0, y: 0, w: 1, h: 1 }), ...patch };
            panel.slot.x = clamp01(panel.slot.x);
            panel.slot.y = clamp01(panel.slot.y);
            panel.slot.w = Math.max(0.04, Math.min(1 - panel.slot.x, Number(panel.slot.w) || 0.1));
            panel.slot.h = Math.max(0.04, Math.min(1 - panel.slot.y, Number(panel.slot.h) || 0.1));
            updated = panel;
          }
        }
      }
      if (updated) {
        next.layout_overrides = next.layout_overrides || { version: 1, panels: {} };
        next.layout_overrides.panels = next.layout_overrides.panels || {};
        next.layout_overrides.panels[updated.panel_id] = {
          box: { ...updated.slot },
          shape: updated.shape || "rect",
        };
      }
      return next;
    });
  };

  const beginEditorDrag = (event, kind, panel, item = null) => {
    if (!editorSurfaceRef.current || !panel) return;
    event.preventDefault();
    event.stopPropagation();
    const surfaceRect = editorSurfaceRef.current.getBoundingClientRect();
    if (item) selectLetteringItem(item);
    setSelectedLayoutPanel(panel.panel_id);
    setEditorDrag({
      kind,
      panelId: panel.panel_id,
      targetItem: item ? { panel_id: item.panel_id, kind: item.kind, index: item.index } : null,
      startX: event.clientX,
      startY: event.clientY,
      surfaceW: Math.max(1, surfaceRect.width),
      surfaceH: Math.max(1, surfaceRect.height),
      originalSlot: { ...(panel.slot || { x: 0, y: 0, w: 1, h: 1 }) },
      originalRect: item ? { ...(item.rect || { x: 0, y: 0, w: 0.2, h: 0.1 }) } : null,
      originalTail: item ? { ...(item.tail || { targetX: 0.5, targetY: 0.45 }) } : null,
    });
  };

  useEffect(() => {
    if (!editorDrag) return;
    const onMove = (event) => {
      const dxPage = (event.clientX - editorDrag.startX) / editorDrag.surfaceW;
      const dyPage = (event.clientY - editorDrag.startY) / editorDrag.surfaceH;
      const slot = editorDrag.originalSlot || { x: 0, y: 0, w: 1, h: 1 };
      const sx = Math.max(0.01, Number(slot.w) || 1);
      const sy = Math.max(0.01, Number(slot.h) || 1);
      if (editorDrag.kind === "word-move" && editorDrag.targetItem && editorDrag.originalRect) {
        updateLetteringItem({
          rect: {
            x: (Number(editorDrag.originalRect.x) || 0) + dxPage / sx,
            y: (Number(editorDrag.originalRect.y) || 0) + dyPage / sy,
          },
        }, editorDrag.targetItem);
      } else if (editorDrag.kind === "word-resize" && editorDrag.targetItem && editorDrag.originalRect) {
        updateLetteringItem({
          rect: {
            w: (Number(editorDrag.originalRect.w) || 0.1) + dxPage / sx,
            h: (Number(editorDrag.originalRect.h) || 0.1) + dyPage / sy,
          },
        }, editorDrag.targetItem);
      } else if (editorDrag.kind === "tail-target" && editorDrag.targetItem && editorDrag.originalTail) {
        updateLetteringItem({
          tail: {
            targetX: (Number(editorDrag.originalTail.targetX) || 0.5) + dxPage / sx,
            targetY: (Number(editorDrag.originalTail.targetY) || 0.45) + dyPage / sy,
          },
        }, editorDrag.targetItem);
      } else if (editorDrag.kind === "panel-move") {
        updatePanelSlot({
          x: (Number(slot.x) || 0) + dxPage,
          y: (Number(slot.y) || 0) + dyPage,
        }, editorDrag.panelId);
      } else if (editorDrag.kind === "panel-resize") {
        updatePanelSlot({
          w: (Number(slot.w) || 0.1) + dxPage,
          h: (Number(slot.h) || 0.1) + dyPage,
        }, editorDrag.panelId);
      }
    };
    const onUp = () => setEditorDrag(null);
    window.addEventListener("mousemove", onMove);
    window.addEventListener("mouseup", onUp);
    return () => {
      window.removeEventListener("mousemove", onMove);
      window.removeEventListener("mouseup", onUp);
    };
  }, [editorDrag]);

  const nudgePanelSlot = (dx, dy, dw = 0, dh = 0) => {
    const data = selectedLayoutData();
    if (!data) return;
    const s = data.panel.slot || {};
    updatePanelSlot({
      x: (Number(s.x) || 0) + dx,
      y: (Number(s.y) || 0) + dy,
      w: (Number(s.w) || 0.1) + dw,
      h: (Number(s.h) || 0.1) + dh,
    });
  };

  const saveLetteringOverrides = async () => {
    if (!activeProject || activeChapter == null || !letteringEditor) return;
    setLetteringSaving(true);
    try {
      const pageNo = chapterResult?.pages?.[viewPage]?.page_number;
      const { data } = await axios.post(
        `${API}/api/manga/chapter_editor/${USER_ID}/${activeProject.project_id}/${activeChapter}`,
        {
          lettering_overrides: letteringEditor.overrides,
          layout_overrides: letteringEditor.layout_overrides,
          pages: pageNo ? [pageNo] : [],
          merge: false,
        }
      );
      if (data?.recomposed_pages?.length) {
        setChapterResult(prev => {
          if (!prev) return prev;
          const replacements = new Map(data.recomposed_pages.map(p => [p.page_number, p.b64]));
          return {
            ...prev,
            pages: (prev.pages || []).map(p => replacements.has(p.page_number) ? { ...p, b64: replacements.get(p.page_number) } : p),
          };
        });
      }
      setLetteringEditor(prev => prev ? {
        ...prev,
        overrides: data.overrides || data.lettering_overrides || prev.overrides,
        lettering_overrides: data.lettering_overrides || data.overrides || prev.lettering_overrides,
        layout_overrides: data.layout_overrides || prev.layout_overrides,
      } : prev);
      setEditorWarnings(data.warnings || []);
    } catch(e) {
      alert("Could not save lettering edits: " + (e?.response?.data?.detail || e.message));
    } finally {
      setLetteringSaving(false);
    }
  };

  const submitPanelRepair = async () => {
    if (!activeProject || activeChapter == null || !selectedRepairPanel) return;
    if (!panelRepairText.trim()) {
      alert("Describe what should change in the selected panel.");
      return;
    }
    setPanelRepairSaving(true);
    try {
      const { data } = await axios.post(
        `${API}/api/manga/panel_repair/${USER_ID}/${activeProject.project_id}/${activeChapter}`,
        {
          panel_id: selectedRepairPanel,
          error_type: panelRepairType,
          user_correction: panelRepairText,
          renderer_quality: panelRepairQuality,
        }
      );
      if (data?.page_number && data?.b64) {
        setChapterResult(prev => {
          if (!prev) return prev;
          return {
            ...prev,
            pages: (prev.pages || []).map(p => p.page_number === data.page_number ? { ...p, b64: data.b64 } : p),
          };
        });
      }
      setPanelReview(prev => prev ? { ...prev, corrections: data.corrections || prev.corrections } : prev);
      await openPanelRepair();
      setPanelRepairText("");
    } catch(e) {
      alert("Could not repair panel: " + (e?.response?.data?.detail || e.message));
    } finally {
      setPanelRepairSaving(false);
    }
  };

  const styleLabel = (s) => ({
    manhwa:         "Manhwa (Korean webtoon — vertical strips, vibrant color)",
    manga:          "Manga (Japanese — page layout, ink style)",
    comic_book:     "Comic Book (American — bold, dynamic, Marvel/DC style)",
    childrens_book: "Children's Book (warm, whimsical, storybook illustration)",
  }[s] || "Manga");

  // ── Render: character customization ──────────────────────────────────────────
  if (charCustomize) {
    const allFields = ["hair", "eyes", "build", "skin", "signature_outfit", "distinctive_features"];
    const activeChars = Object.entries(charCustomize).filter(([,i]) => i.presence === "active");
    const otherChars = Object.entries(charCustomize).filter(([,i]) => i.presence !== "active");
    const displayChars = showAllChars ? Object.entries(charCustomize) : activeChars;

    return (
      <Card>
        <div style={{ fontSize: 15, fontWeight: 700, color: "#e8e8f0", marginBottom: 6 }}>
          Review & customize characters
        </div>
        <div style={{ fontSize: 12, color: "#6b7280", marginBottom: 12, lineHeight: 1.6 }}>
          Edit any field, upload a face photo for resemblance, or check the box
          to generate a reference sheet for background/mentioned characters.
        </div>
        {otherChars.length > 0 && (
          <motion.button whileHover={{ scale: 1.02 }}
            onClick={() => setShowAllChars(!showAllChars)}
            style={{ marginBottom: 12, background: "#1e1e32", border: "1px solid #2a2a40",
              borderRadius: 6, padding: "6px 12px", color: "#9ca3af", cursor: "pointer", fontSize: 11 }}>
            {showAllChars ? "Hide" : "Show"} {otherChars.length} background/mentioned characters
          </motion.button>
        )}

        <div style={{ maxHeight: 480, overflowY: "auto", paddingRight: 4 }}>
        {displayChars.map(([name, info]) => {
          const isActive = info.presence === "active";
          const presenceColor = { active: "#00C853", mentioned: "#F59E0B", background: "#6b7280" }[info.presence] || "#6b7280";
          return (
            <div key={name} style={{ marginBottom: 14, padding: "12px 14px",
              background: "#0d0d18", border: `1px solid ${isActive ? "#1e1e32" : "#0d0d18"}`,
              borderRadius: 10, opacity: isActive ? 1 : 0.85 }}>
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 6 }}>
                <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                  <span style={{ fontSize: 13, fontWeight: 700, color: "#6C63FF" }}>{name}</span>
                  <span style={{ fontSize: 9, color: presenceColor, background: `${presenceColor}15`,
                    padding: "2px 6px", borderRadius: 4, textTransform: "uppercase", fontWeight: 700 }}>
                    {info.presence}
                  </span>
                </div>
                {info.aliases?.length > 0 && (
                  <span style={{ fontSize: 10, color: "#6b7280" }}>aka: {info.aliases.join(", ")}</span>
                )}
              </div>
              {info.based_on && (
                <div style={{ fontSize: 11, color: "#F59E0B", marginBottom: 6, padding: "3px 8px",
                  background: "rgba(245,158,11,0.08)", borderRadius: 6 }}>
                  Based on: {info.based_on}
                </div>
              )}

              {/* Generate sheet checkbox */}
              <label style={{ display: "flex", alignItems: "center", gap: 6, fontSize: 11,
                color: "#9ca3af", marginBottom: 8, cursor: "pointer" }}>
                <input type="checkbox"
                  checked={info.generate_sheet !== false}
                  onChange={e => setCharCustomize(prev => ({
                    ...prev, [name]: { ...prev[name], generate_sheet: e.target.checked }
                  }))}
                />
                Generate reference sheet for this character
              </label>

              {/* Photo upload */}
              <div style={{ marginBottom: 8 }}>
                <label style={{ fontSize: 10, color: "#6C63FF", cursor: "pointer" }}>
                  📷 Upload face photo for resemblance
                  <input type="file" accept="image/*" style={{ display: "none" }}
                    onChange={e => {
                      const f = e.target.files[0];
                      if (f) setCharCustomize(prev => ({
                        ...prev, [name]: { ...prev[name], photo: f, photoName: f.name }
                      }));
                    }} />
                </label>
                {info.photoName && (
                  <span style={{ fontSize: 10, color: "#00C853", marginLeft: 8 }}>
                    ✓ {info.photoName}
                  </span>
                )}
              </div>

              {/* Fields — collapsed for non-active unless expanded */}
              {allFields.map(field => {
                const isVague = (info.vague_fields || []).includes(field);
                const current = info.current?.[field] || "";
                return (
                  <div key={field} style={{ marginBottom: 5 }}>
                    <label style={{ fontSize: 10, color: isVague ? "#F59E0B" : "#6b7280" }}>
                      {isVague ? "⚠ " : ""}{field.replace(/_/g, " ")}
                    </label>
                    <input
                      placeholder={current || "not set"}
                      value={info.overrides?.[field] || ""}
                      onChange={e => setCharCustomize(prev => ({
                        ...prev, [name]: {
                          ...prev[name],
                          overrides: { ...prev[name].overrides, [field]: e.target.value }
                        }
                      }))}
                      style={{ width: "100%", background: "#060610",
                        border: `1px solid ${isVague ? "rgba(245,158,11,0.3)" : "#1e1e32"}`,
                        borderRadius: 5, padding: "4px 8px", color: "#e8e8f0", fontSize: 11 }}
                    />
                  </div>
                );
              })}
            </div>
          );
        })}
        </div>

        {/* Add custom character button */}
        <motion.button whileHover={{ scale: 1.01 }}
          onClick={() => {
            const name = prompt("Character name:");
            if (!name || !name.trim()) return;
            setCharCustomize(prev => ({
              ...prev,
              [name.trim()]: {
                presence: "active",
                vague_fields: ["hair", "eyes", "build", "skin", "signature_outfit", "distinctive_features"],
                based_on: null,
                aliases: [],
                current: {},
                generate_sheet: true,
                overrides: {},
                photo: null,
                photoName: null,
                user_added: true,
              }
            }));
            setShowAllChars(true);
          }}
          style={{ width: "100%", marginTop: 10, background: "rgba(108,99,255,0.1)",
            border: "1px dashed #6C63FF", borderRadius: 8, padding: "10px 14px",
            color: "#6C63FF", cursor: "pointer", fontSize: 12, fontWeight: 600 }}>
          + Add character (not detected by AI)
        </motion.button>

        {/* Dev: Export / Import bible JSON for copy-paste between runs */}
        <div style={{ display: "flex", gap: 8, marginTop: 8 }}>
          <motion.button whileHover={{ scale: 1.02 }}
            onClick={() => {
              // Export current state (with any overrides applied) as JSON
              const exportBible = { characters: {} };
              for (const [name, info] of Object.entries(charCustomize)) {
                exportBible.characters[name] = {
                  presence: info.presence || "active",
                  aliases: info.aliases || [],
                  based_on: info.based_on || null,
                  ...info.current,
                  ...Object.fromEntries(
                    Object.entries(info.overrides || {}).filter(([, v]) => v && v.trim())
                  ),
                };
              }
              const json = JSON.stringify(exportBible, null, 2);
              navigator.clipboard.writeText(json).then(
                () => alert(`Copied ${Object.keys(exportBible.characters).length} characters to clipboard.`),
                () => {
                  // Fallback: show in prompt
                  window.prompt("Copy this JSON:", json);
                }
              );
            }}
            style={{ flex: 1, background: "#1e1e32", border: "1px solid #2a2a40",
              borderRadius: 6, padding: "6px 10px", color: "#9ca3af",
              cursor: "pointer", fontSize: 11 }}>
            📋 Copy current as JSON
          </motion.button>
          <motion.button whileHover={{ scale: 1.02 }}
            onClick={() => {
              const raw = prompt("Paste character bible JSON:");
              if (!raw || !raw.trim()) return;
              try {
                const parsed = JSON.parse(raw);
                const chars = parsed.characters || parsed;  // accept either format
                const newState = { ...charCustomize };
                for (const [name, desc] of Object.entries(chars)) {
                  const fields = ["hair", "eyes", "build", "skin",
                                  "signature_outfit", "distinctive_features",
                                  "age_appearance", "gender_presentation"];
                  const overrides = {};
                  for (const f of fields) {
                    if (desc[f]) overrides[f] = desc[f];
                  }
                  newState[name] = {
                    presence: desc.presence || "active",
                    vague_fields: [],
                    based_on: desc.based_on || null,
                    aliases: desc.aliases || [],
                    current: { ...desc },
                    overrides,
                    generate_sheet: true,
                    photo: null,
                    photoName: null,
                    user_added: !charCustomize[name],
                  };
                }
                setCharCustomize(newState);
                alert(`Imported ${Object.keys(chars).length} characters.`);
              } catch(e) {
                alert("Invalid JSON: " + e.message);
              }
            }}
            style={{ flex: 1, background: "#1e1e32", border: "1px solid #2a2a40",
              borderRadius: 6, padding: "6px 10px", color: "#9ca3af",
              cursor: "pointer", fontSize: 11 }}>
            📥 Paste JSON
          </motion.button>
        </div>

        <div style={{ display: "flex", gap: 10, marginTop: 10 }}>
          <PrimaryButton onClick={submitCustomizations} loading={customizing}
            style={{ flex: 1, justifyContent: "center" }}>
            ✦ Apply & generate sheets
          </PrimaryButton>
          <motion.button whileHover={{ scale: 1.02 }}
            onClick={() => { setCharCustomize(null); submitCustomizations(); }}
            style={{ flex: 1, background: "#1e1e32", border: "1px solid #2a2a40",
              borderRadius: 8, padding: "8px 14px", color: "#9ca3af",
              cursor: "pointer", fontSize: 12 }}>
            Accept all defaults
          </motion.button>
        </div>
      </Card>
    );
  }

  // ── Render: project view ─────────────────────────────────────────────────────
  if (activeProject) {
    const chapters     = activeProject.chapters || [];
    const completedChs = chapters.filter(c => c.status === "completed").length;
    const progressPct  = Math.round(completedChs / Math.max(chapters.length, 1) * 100);

    return (
      <div>
        {/* Header */}
        <div style={{ display: "flex", alignItems: "center", gap: 12, marginBottom: 20 }}>
          <motion.button
            whileHover={{ scale: 1.04 }}
            onClick={() => { setActiveProject(null); setChapterResult(null); loadProjects(); }}
            style={{ background: "#1e1e32", border: "1px solid #2a2a40", borderRadius: 8,
              padding: "6px 14px", color: "#9ca3af", fontSize: 12, cursor: "pointer" }}
          >
            ← Projects
          </motion.button>
          <div>
            <div style={{ fontSize: 17, fontWeight: 700, color: "#e8e8f0" }}>
              {activeProject.title}
            </div>
            <div style={{ fontSize: 11, color: "#6b7280", marginTop: 2 }}>
              {activeProject.style?.toUpperCase()} · {activeProject.tier} · {activeProject.color_mode === "bw" ? "B&W" : "Color"} · {chapters.length} chapters
              · {completedChs}/{chapters.length} done
            </div>
          </div>
          <div style={{ marginLeft: "auto", fontSize: 12, color: "#6b7280" }}>
            ${activeProject.cost_spent_usd?.toFixed(2) || "0.00"} / ${activeProject.cost_estimate_usd?.toFixed(2)} spent
          </div>
        </div>

        {/* Progress bar */}
        <div style={{ height: 3, background: "#1e1e32", borderRadius: 2,
          overflow: "hidden", marginBottom: 20 }}>
          <motion.div
            initial={{ width: 0 }}
            animate={{ width: `${progressPct}%` }}
            transition={{ duration: 0.6 }}
            style={{ height: "100%", background: "linear-gradient(90deg,#6C63FF,#00E5FF)", borderRadius: 2 }}
          />
        </div>

        <div style={{ display: "grid", gridTemplateColumns: "280px 1fr", gap: 20 }}>
          {/* Chapter list */}
          <div>
            <Card>
              <div style={{ fontSize: 11, color: "#6b7280", textTransform: "uppercase",
                letterSpacing: "0.08em", marginBottom: 12, fontWeight: 700 }}>
                Chapters
              </div>
              {chapters.map((ch, idx) => {
                const isActive  = activeChapter === idx;
                const isLoading = chapterLoading && isActive;
                const color     = chapterStatusColor(ch.status);
                return (
                  <motion.div
                    key={idx}
                    whileHover={{ x: 2 }}
                    onClick={() => { setActiveChapter(idx); setChapterResult(null); setLetteringEditor(null); setSelectedLetteringItem(null); setSelectedLayoutPanel(null); setViewPage(0); }}
                    style={{
                      padding: "10px 12px", borderRadius: 8, cursor: "pointer",
                      marginBottom: 6,
                      background: isActive ? "rgba(108,99,255,0.08)" : "transparent",
                      border: `1px solid ${isActive ? "#6C63FF" : "#1e1e32"}`,
                    }}
                  >
                    <div style={{ display: "flex", justifyContent: "space-between",
                      alignItems: "center" }}>
                      <span style={{ fontSize: 12, color: "#e8e8f0", fontWeight: isActive ? 700 : 400 }}>
                        Ch. {ch.chapter_number}
                      </span>
                      {isLoading
                        ? <Spinner size={12} />
                        : <span style={{ fontSize: 10, color, fontWeight: 700,
                            textTransform: "uppercase" }}>{ch.status}</span>
                      }
                    </div>
                    <div style={{ fontSize: 10, color: "#6b7280", marginTop: 2,
                      overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                      {ch.title !== `Chapter ${ch.chapter_number}` ? ch.title : `${ch.word_count || "?"} words`}
                      {ch.planned_panels > 0 && ` · ${ch.planned_panels} panels`}
                      {ch.total_pages > 0 && ` · ${ch.total_pages} pg`}
                    </div>
                    {ch.status === "completed" && (
                      <div style={{ fontSize: 10, color: "#00C853", marginTop: 2 }}>
                        ✓ {ch.total_pages} pages · {ch.generated_panels} panels
                      </div>
                    )}
                  </motion.div>
                );
              })}
            </Card>
          </div>

          {/* Right panel */}
          <Card>
            {activeChapter === null ? (
              <div style={{ color: "#6b7280", fontSize: 13, textAlign: "center",
                paddingTop: 40 }}>
                Select a chapter to generate
              </div>
            ) : (() => {
              const ch = chapters[activeChapter];
              return (
                <>
                  <div style={{ fontSize: 15, fontWeight: 700, color: "#e8e8f0",
                    marginBottom: 4 }}>
                    Chapter {ch.chapter_number}{ch.title !== `Chapter ${ch.chapter_number}` ? ` — ${ch.title}` : ""}
                  </div>
                  <div style={{ fontSize: 11, color: "#6b7280", marginBottom: 16 }}>
                    {ch.word_count || "?"} words
                    {ch.planned_panels ? ` · ${ch.planned_panels} panels planned` : ""}
                    {ch.total_pages   ? ` · ${ch.total_pages} pages` : ""}
                    {!ch.planned_panels && ch.word_count && (() => {
                      const ppp = activeProject.style === "manhwa" ? 4 : 6;
                      const wpp = activeProject.style === "manhwa" ? 35 : 40;
                      const estPanels = Math.max(12, Math.ceil(ch.word_count / wpp));
                      const estPages  = Math.ceil(estPanels / ppp);
                      return ` · ~${estPanels} panels · ~${estPages} pages estimated`;
                    })()}
                  </div>

                  {/* Characters available */}
                  {activeProject.character_bible?.characters && (
                    <div style={{ marginBottom: 16, padding: "8px 12px",
                      background: "rgba(108,99,255,0.06)", border: "1px solid rgba(108,99,255,0.15)",
                      borderRadius: 8, fontSize: 11, color: "#9ca3af" }}>
                      <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                        <span style={{ color: "#6C63FF", fontWeight: 700 }}>Character bible:</span>
                        <span style={{ flex: 1 }}>{Object.keys(activeProject.character_bible.characters).join(", ")}</span>
                        <motion.button
                          whileHover={{ scale: 1.02 }}
                          onClick={openCharacterSheetEditor}
                          style={{
                            background: "rgba(108,99,255,0.15)",
                            border: "1px solid rgba(108,99,255,0.35)",
                            borderRadius: 6,
                            padding: "4px 10px",
                            color: "#c7c3ff",
                            fontSize: 11,
                            cursor: "pointer",
                            fontWeight: 700,
                          }}
                        >
                          Edit sheets
                        </motion.button>
                      </div>
                    </div>
                  )}

                  {/* Live progress during generation */}
                  {chapterLoading && activeChapter !== null && (
                    <motion.div
                      initial={{ opacity: 0 }}
                      animate={{ opacity: 1 }}
                      style={{ padding: "14px 16px", background: "rgba(0,229,255,0.06)",
                        border: "1px solid rgba(0,229,255,0.2)", borderRadius: 10,
                        marginBottom: 16 }}>
                      <div style={{ display: "flex", alignItems: "center", gap: 10, marginBottom: 8 }}>
                        <Spinner size={14} />
                        <span style={{ fontSize: 12, color: "#00E5FF", flex: 1 }}>{jobPhase || "Working…"}</span>
                      </div>
                      {/* Panel progress bar */}
                      {(() => {
                        const stats = chapterResult || chapterJob || {};
                        if (!stats.total_panels) return null;
                        return (
                          <div style={{ marginBottom: 6 }}>
                            <div style={{ display: "flex", justifyContent: "space-between", fontSize: 10, color: "#6b7280", marginBottom: 3 }}>
                              <span>Panels: {stats.done_panels || 0} / {stats.total_panels}</span>
                              <span>Pages: {stats.done_pages || 0} / {stats.total_pages}</span>
                            </div>
                            <div style={{ height: 6, background: "#1e1e32", borderRadius: 3, overflow: "hidden" }}>
                              <div style={{
                                height: "100%",
                                width: `${Math.round((stats.done_panels || 0) / stats.total_panels * 100)}%`,
                                background: "linear-gradient(90deg, #6C63FF, #00E5FF)",
                                borderRadius: 3,
                                transition: "width 0.5s ease",
                              }} />
                            </div>
                          </div>
                        );
                      })()}
                      {chapterResult?.cost_usd > 0 && (
                        <div style={{ fontSize: 10, color: "#6b7280", textAlign: "right" }}>
                          Running cost: ${chapterResult.cost_usd.toFixed(3)}
                        </div>
                      )}
                      <MangaWorkflowDiagram job={chapterJob} />
                    </motion.div>
                  )}

                  {/* Result: page viewer */}
                  {chapterResult && (
                    <motion.div initial={{ opacity: 0 }} animate={{ opacity: 1 }}>
                      <div style={{ fontSize: 12, color: chapterResult.streaming ? "#00E5FF" : "#00C853", fontWeight: 700,
                        marginBottom: 12 }}>
                        {chapterResult.preview_mode === "storyboard" && chapterResult.streaming
                          ? `Storyboard preview: ${chapterResult.done_pages || 0} / ${chapterResult.total_pages} pages ready...`
                          : chapterResult.preview_mode === "storyboard"
                          ? `Storyboard preview: ${chapterResult.total_panels} panels · ${chapterResult.total_pages} pages · $0 image cost`
                          : chapterResult.final_editor
                          ? `Final page editor: ${chapterResult.total_pages} pages loaded`
                          : chapterResult.streaming
                          ? `⏳ ${chapterResult.done_pages || 0} / ${chapterResult.total_pages} pages ready…`
                          : `✓ ${chapterResult.total_panels} panels · ${chapterResult.total_pages} pages generated`
                        }
                      </div>
                      {chapterResult.preview_mode === "storyboard" && chapterResult.qa_summary && (
                        <div style={{
                          display: "grid",
                          gridTemplateColumns: "repeat(5, minmax(0, 1fr))",
                          gap: 8,
                          marginBottom: 12,
                        }}>
                          {[
                            ["QA flags", chapterResult.qa_summary.issues || 0],
                            ["Dialogue", chapterResult.qa_summary.dialogue_issues || 0],
                            ["Cutscenes", chapterResult.qa_summary.cutscene_issues || 0],
                            ["Fights", chapterResult.qa_summary.fight_issues || 0],
                            ["Env", chapterResult.qa_summary.environment_issues || 0],
                          ].map(([label, value]) => (
                            <div key={label} style={{
                              background: "#0d0d18",
                              border: "1px solid #1e1e32",
                              borderRadius: 8,
                              padding: "8px 10px",
                            }}>
                              <div style={{ fontSize: 9, color: "#6b7280", textTransform: "uppercase", letterSpacing: "0.08em" }}>
                                {label}
                              </div>
                              <div style={{ fontSize: 15, fontWeight: 800, color: value ? "#F59E0B" : "#00C853" }}>
                                {value}
                              </div>
                            </div>
                          ))}
                        </div>
                      )}
                      {promptAuditBlockers().length > 0 && (
                        <div style={{
                          marginBottom: 12,
                          background: "rgba(255,107,107,0.08)",
                          border: "1px solid rgba(255,107,107,0.32)",
                          borderRadius: 8,
                          padding: "10px 12px",
                          color: "#FFB4B4",
                          fontSize: 11,
                          lineHeight: 1.45,
                        }}>
                          <div style={{ color: "#FF6B6B", fontWeight: 900, textTransform: "uppercase", fontSize: 10, letterSpacing: "0.08em", marginBottom: 6 }}>
                            Preflight issues
                          </div>
                          {promptAuditBlockers().slice(0, 8).map((item, idx) => (
                            <div key={`${item.panel_id || idx}-${idx}`} style={{ marginBottom: 5 }}>
                              <span style={{ color: "#e8e8f0", fontWeight: 900 }}>{item.panel_id || `Panel ${idx + 1}`}</span>
                              <span style={{ color: "#9ca3af" }}> · {(item.issues || []).join(" · ")}</span>
                            </div>
                          ))}
                        </div>
                      )}
                      {(chapterResult.final_editor || letteringEditor) && (editorWarnings.length > 0 || (chapterResult.warnings || []).length > 0) && (
                        <div style={{
                          marginBottom: 12,
                          background: "rgba(245,158,11,0.08)",
                          border: "1px solid rgba(245,158,11,0.30)",
                          borderRadius: 8,
                          padding: "10px 12px",
                          color: "#F59E0B",
                          fontSize: 11,
                          lineHeight: 1.45,
                        }}>
                          {[...(editorWarnings || []), ...((chapterResult.warnings || []).filter(w => !(editorWarnings || []).includes(w)))].slice(0, 5).map((w, idx) => (
                            <div key={`editor-warning-${idx}`}>{w}</div>
                          ))}
                        </div>
                      )}

                      {/* Page navigation */}
                      {chapterResult.final_editor && (!chapterResult.pages || chapterResult.pages.length === 0) && (
                        <div style={{
                          background: "#0d0d18",
                          border: "1px dashed #2a2a40",
                          borderRadius: 10,
                          padding: 18,
                          color: "#9ca3af",
                          fontSize: 13,
                          textAlign: "center",
                          marginBottom: 12,
                        }}>
                          No generated final pages are available for this chapter yet.
                          <div style={{ marginTop: 10, display: "flex", gap: 8, justifyContent: "center" }}>
                            <button onClick={() => previewChapter(activeChapter, true)}
                              style={{ background: "rgba(0,229,255,0.10)", border: "1px solid rgba(0,229,255,0.32)",
                                borderRadius: 8, color: "#00E5FF", padding: "8px 12px", cursor: "pointer", fontWeight: 800 }}>
                              Open storyboard preview
                            </button>
                          </div>
                        </div>
                      )}
                      {chapterResult.pages?.length > 0 && (
                        <>
                          <div style={{ display: "flex", alignItems: "center",
                            gap: 10, marginBottom: 10 }}>
                            <motion.button
                              whileHover={{ scale: 1.05 }}
                              onClick={() => setViewPage(p => Math.max(0, p - 1))}
                              disabled={viewPage === 0}
                              style={{ background: "#1e1e32", border: "1px solid #2a2a40",
                                borderRadius: 6, padding: "4px 12px", color: "#9ca3af",
                                cursor: "pointer", fontSize: 13,
                                opacity: viewPage === 0 ? 0.3 : 1 }}>
                              ‹
                            </motion.button>
                            <span style={{ fontSize: 12, color: "#6b7280" }}>
                              Page {viewPage + 1} / {chapterResult.pages.length}
                            </span>
                            <motion.button
                              whileHover={{ scale: 1.05 }}
                              onClick={() => setViewPage(p => Math.min(chapterResult.pages.length - 1, p + 1))}
                              disabled={viewPage >= chapterResult.pages.length - 1}
                              style={{ background: "#1e1e32", border: "1px solid #2a2a40",
                                borderRadius: 6, padding: "4px 12px", color: "#9ca3af",
                                cursor: "pointer", fontSize: 13,
                                opacity: viewPage >= chapterResult.pages.length - 1 ? 0.3 : 1 }}>
                              ›
                            </motion.button>
                            {/* Download current page */}
                            <motion.button
                              whileHover={{ scale: 1.02 }}
                              onClick={() => {
                                const pg  = chapterResult.pages[viewPage];
                                const a   = document.createElement("a");
                                a.href    = `data:image/jpeg;base64,${pg.b64}`;
                                a.download= `${activeProject.title}_ch${ch.chapter_number}_page${pg.page_number}.jpg`;
                                a.click();
                              }}
                              style={{ marginLeft: "auto", background: "#1e1e32",
                                border: "1px solid #2a2a40", borderRadius: 8,
                                padding: "6px 14px", color: "#e8e8f0",
                                fontSize: 12, cursor: "pointer", fontWeight: 600 }}>
                              ⬇ Page
                            </motion.button>
                            {/* Download all pages */}
                            <motion.button
                              whileHover={{ scale: 1.02 }}
                              onClick={async () => {
                                for (const pg of chapterResult.pages) {
                                  const a   = document.createElement("a");
                                  a.href    = `data:image/jpeg;base64,${pg.b64}`;
                                  a.download= `${activeProject.title}_ch${ch.chapter_number}_page${pg.page_number}.jpg`;
                                  a.click();
                                  await new Promise(r => setTimeout(r, 200));
                                }
                              }}
                              style={{ background: "rgba(108,99,255,0.12)",
                                border: "1px solid rgba(108,99,255,0.3)",
                                borderRadius: 8, padding: "6px 14px",
                                color: "#6C63FF", fontSize: 12, cursor: "pointer",
                                fontWeight: 600 }}>
                              ⬇ All pages
                            </motion.button>
                            <motion.button
                              whileHover={{ scale: 1.02 }}
                              onClick={() => letteringEditor ? setLetteringEditor(null) : openLetteringEditor()}
                              style={{ background: letteringEditor ? "rgba(245,158,11,0.12)" : "rgba(0,229,255,0.10)",
                                border: `1px solid ${letteringEditor ? "rgba(245,158,11,0.35)" : "rgba(0,229,255,0.32)"}`,
                                borderRadius: 8, padding: "6px 14px",
                                color: letteringEditor ? "#F59E0B" : "#00E5FF", fontSize: 12, cursor: "pointer",
                                fontWeight: 700 }}>
                              {letteringEditor ? "Close lettering" : "Edit lettering"}
                            </motion.button>
                            <motion.button
                              whileHover={{ scale: 1.02 }}
                              onClick={() => panelReview ? setPanelReview(null) : openPanelRepair()}
                              style={{ background: panelReview ? "rgba(245,158,11,0.12)" : "rgba(0,200,83,0.10)",
                                border: `1px solid ${panelReview ? "rgba(245,158,11,0.35)" : "rgba(0,200,83,0.32)"}`,
                                borderRadius: 8, padding: "6px 14px",
                                color: panelReview ? "#F59E0B" : "#00C853", fontSize: 12, cursor: "pointer",
                                fontWeight: 700 }}>
                              {panelReview ? "Close repair" : "Fix panel"}
                            </motion.button>
                          </div>

                          {/* Page image */}
                          {(() => {
                            const editorPage = currentLetteringPage();
                            const selected = selectedLetteringData();
                            const repairPage = currentPanelReviewPage();
                            const repairSelected = selectedRepairData();
                            const useLiveEditor = editorPageUsesRawPanels(editorPage);
                            const pageW = Number(letteringEditor?.page_size?.w || 800);
                            const pageH = Number(letteringEditor?.page_size?.h || 1130);
                            const pct = (value) => `${(Number(value) || 0) * 100}%`;
                            const itemPageBox = (panel, item) => {
                              const slot = panel.slot || { x: 0, y: 0, w: 1, h: 1 };
                              const r = item.rect || { x: 0, y: 0, w: 0.2, h: 0.1 };
                              return {
                                left: slot.x + r.x * slot.w,
                                top: slot.y + r.y * slot.h,
                                width: r.w * slot.w,
                                height: r.h * slot.h,
                              };
                            };
                            const renderWordWindow = (panel, item) => {
                              const box = itemPageBox(panel, item);
                              const active = letteringKey(item) === letteringKey(selectedLetteringItem);
                              const canMove = editorTool === "bubble";
                              const canTextEdit = editorTool === "text" && active;
                              const isCaption = item.kind === "caption";
                              const isDialog = item.kind === "dialog";
                              const isSfx = item.kind === "sfx";
                              const windowStyle = {
                                position: "absolute",
                                left: pct(box.left),
                                top: pct(box.top),
                                width: pct(box.width),
                                height: pct(box.height),
                                zIndex: active ? 45 : 35,
                                opacity: item.hidden ? 0.35 : 1,
                                cursor: canMove ? "move" : canTextEdit ? "text" : "pointer",
                                outline: active ? "2px solid #00E5FF" : "1px solid rgba(255,255,255,0.35)",
                                outlineOffset: active ? 2 : 0,
                                overflow: "hidden",
                                boxSizing: "border-box",
                                userSelect: canTextEdit ? "text" : "none",
                              };
                              if (isCaption) {
                                Object.assign(windowStyle, {
                                  background: "#15152b",
                                  color: "#f8fafc",
                                  border: "1px solid rgba(248,250,252,0.72)",
                                  borderLeft: "5px solid #6C63FF",
                                  borderRadius: 2,
                                  padding: "0.45em 0.55em",
                                  fontFamily: "\"Trebuchet MS\", Arial, sans-serif",
                                  fontSize: "clamp(8px, 1.25vw, 15px)",
                                  fontWeight: 800,
                                  lineHeight: 1.22,
                                  textTransform: "uppercase",
                                });
                              } else if (isDialog) {
                                Object.assign(windowStyle, {
                                  background: "#fff",
                                  color: "#111827",
                                  border: "2px solid #111827",
                                  borderRadius: "52% 48% 50% 46% / 47% 52% 48% 53%",
                                  padding: "0.55em 0.75em",
                                  fontFamily: "\"Trebuchet MS\", Arial, sans-serif",
                                  fontSize: "clamp(8px, 1.2vw, 15px)",
                                  fontWeight: 800,
                                  lineHeight: 1.12,
                                  textAlign: "center",
                                  display: "flex",
                                  alignItems: "center",
                                  justifyContent: "center",
                                });
                              } else {
                                Object.assign(windowStyle, {
                                  background: "rgba(255,255,255,0.78)",
                                  color: "#111827",
                                  border: "1px solid rgba(17,24,39,0.7)",
                                  borderRadius: 3,
                                  padding: "0.25em",
                                  fontFamily: "\"Trebuchet MS\", Arial, sans-serif",
                                  fontSize: "clamp(10px, 1.55vw, 20px)",
                                  fontWeight: 950,
                                  lineHeight: 1,
                                  transform: `rotate(${Number(item.rotation) || -8}deg) scale(${Number(item.scale) || 1})`,
                                });
                              }
                              const children = [
                                <div
                                  key={`${letteringKey(item)}:box`}
                                  role="button"
                                  tabIndex={0}
                                  title={editorTool === "text" ? "Click, edit text directly, then save" : "Drag this word window"}
                                  contentEditable={canTextEdit}
                                  suppressContentEditableWarning
                                  onClick={(event) => {
                                    event.stopPropagation();
                                    selectLetteringItem(item);
                                  }}
                                  onMouseDown={(event) => {
                                    selectLetteringItem(item);
                                    if (canMove) beginEditorDrag(event, "word-move", panel, item);
                                  }}
                                  onBlur={(event) => {
                                    if (canTextEdit) updateLetteringItem({ text: event.currentTarget.innerText }, item);
                                  }}
                                  onInput={(event) => {
                                    if (canTextEdit) updateLetteringItem({ text: event.currentTarget.innerText }, item);
                                  }}
                                  style={windowStyle}
                                >
                                  {item.hidden ? "hidden" : item.text}
                                </div>
                              ];
                              if (active && editorTool === "bubble") {
                                children.push(
                                  <div
                                    key={`${letteringKey(item)}:resize`}
                                    onMouseDown={(event) => beginEditorDrag(event, "word-resize", panel, item)}
                                    title="Resize word window"
                                    style={{
                                      position: "absolute",
                                      left: `calc(${pct(box.left + box.width)} - 8px)`,
                                      top: `calc(${pct(box.top + box.height)} - 8px)`,
                                      width: 16,
                                      height: 16,
                                      zIndex: 60,
                                      borderRadius: 4,
                                      background: "#00E5FF",
                                      border: "2px solid #071018",
                                      cursor: "nwse-resize",
                                    }}
                                  />
                                );
                              }
                              const dialogType = String(item.dialog_type || "speech").toLowerCase();
                              const hasPointTail = isDialog && item.tail && !item.tail.hidden
                                && !["caption", "context", "narrator", "offscreen", "shout", "whisper", "sfx"].includes(dialogType);
                              if (hasPointTail) {
                                const slot = panel.slot || { x: 0, y: 0, w: 1, h: 1 };
                                const r = item.rect || { x: 0, y: 0, w: 0.2, h: 0.1 };
                                const cxNorm = slot.x + (r.x + r.w * 0.5) * slot.w;
                                const cyNorm = slot.y + (r.y + r.h * 0.5) * slot.h;
                                const tipXNorm = slot.x + (Number(item.tail.targetX) || 0.5) * slot.w;
                                const tipYNorm = slot.y + (Number(item.tail.targetY) || 0.45) * slot.h;
                                const cx = cxNorm * pageW;
                                const cy = cyNorm * pageH;
                                const x2 = tipXNorm * pageW;
                                const y2 = tipYNorm * pageH;
                                const rx = Math.max(8, r.w * slot.w * pageW * 0.5);
                                const ry = Math.max(8, r.h * slot.h * pageH * 0.5);
                                let dx = x2 - cx;
                                let dy = y2 - cy;
                                if (Math.abs(dx) < 0.01 && Math.abs(dy) < 0.01) {
                                  dx = 0;
                                  dy = -ry;
                                }
                                const edgeScale = 1 / Math.max(0.001, Math.sqrt((dx * dx) / (rx * rx) + (dy * dy) / (ry * ry)));
                                const bx = cx + dx * edgeScale * 0.98;
                                const by = cy + dy * edgeScale * 0.98;
                                const dist = Math.max(0.001, Math.sqrt((x2 - bx) * (x2 - bx) + (y2 - by) * (y2 - by)));
                                const baseHalf = Math.max(6, Math.min(22, Math.min(rx, ry) * 0.22));
                                const px = -(y2 - by) / dist;
                                const py = (x2 - bx) / dist;
                                const leftX = bx + px * baseHalf;
                                const leftY = by + py * baseHalf;
                                const rightX = bx - px * baseHalf;
                                const rightY = by - py * baseHalf;
                                children.unshift(
                                  <svg
                                    key={`${letteringKey(item)}:tail-triangle`}
                                    viewBox={`0 0 ${pageW} ${pageH}`}
                                    preserveAspectRatio="none"
                                    style={{ position: "absolute", inset: 0, zIndex: 30, pointerEvents: "none" }}
                                  >
                                    <polygon
                                      points={`${leftX},${leftY} ${rightX},${rightY} ${x2},${y2}`}
                                      fill="#fff"
                                      stroke="#111827"
                                      strokeWidth="0.55"
                                      strokeLinejoin="round"
                                    />
                                    {editorTool === "tail" && (
                                      <>
                                        <circle cx={bx} cy={by} r="4" fill="#00E5FF" opacity={active ? 0.9 : 0.4} />
                                        <line x1={bx} y1={by} x2={x2} y2={y2} stroke="#F59E0B" strokeWidth="2" strokeDasharray="8 6" opacity="0.8" />
                                      </>
                                    )}
                                  </svg>
                                );
                                if (editorTool === "tail") {
                                  children.push(
                                    <div
                                      key={`${letteringKey(item)}:tail-handle`}
                                      onClick={(event) => {
                                        event.stopPropagation();
                                        selectLetteringItem(item);
                                      }}
                                      onMouseDown={(event) => beginEditorDrag(event, "tail-target", panel, item)}
                                      title="Drag speech-tail target"
                                      style={{
                                        position: "absolute",
                                        left: `${tipXNorm * 100}%`,
                                        top: `${tipYNorm * 100}%`,
                                        width: active ? 26 : 20,
                                        height: active ? 26 : 20,
                                        transform: "translate(-50%, -50%)",
                                        zIndex: 65,
                                        borderRadius: "50%",
                                        background: "#060610",
                                        border: `${active ? 4 : 3}px solid #F59E0B`,
                                        boxShadow: "0 0 0 2px rgba(255,255,255,0.8)",
                                        cursor: "move",
                                      }}
                                    />
                                  );
                                }
                              }
                              return children;
                            };
                            return (
                              <>
                                <div ref={editorSurfaceRef} style={{
                                  position: "relative",
                                  width: activeProject.style === "manhwa" ? "60%" : "100%",
                                  maxWidth: activeProject.style === "manhwa" ? 400 : "100%",
                                  margin: "0 auto",
                                  aspectRatio: useLiveEditor ? `${pageW} / ${pageH}` : undefined,
                                  background: useLiveEditor ? "#f8fafc" : "transparent",
                                  borderRadius: 6,
                                  border: useLiveEditor ? "1px solid #1e1e32" : "none",
                                  overflow: "hidden",
                                }}>
                                  {useLiveEditor ? (
                                    <>
                                      {(editorPage?.panels || []).map(panel => {
                                        const slot = panel.slot || { x: 0, y: 0, w: 1, h: 1 };
                                        return (
                                          <div
                                            key={`raw-panel-${panel.panel_id}`}
                                            style={{
                                              position: "absolute",
                                              left: pct(slot.x),
                                              top: pct(slot.y),
                                              width: pct(slot.w),
                                              height: pct(slot.h),
                                              overflow: "hidden",
                                              background: "#e5e7eb",
                                              border: "2px solid #050505",
                                              boxSizing: "border-box",
                                              zIndex: 5,
                                            }}
                                          >
                                            {panel.art_b64 || panel.art_url ? (
                                              <img
                                                src={panel.art_url ? `${API}${panel.art_url}` : `data:${panel.art_mime || "image/jpeg"};base64,${panel.art_b64}`}
                                                alt={panel.panel_id}
                                                draggable={false}
                                                style={{
                                                  width: "100%",
                                                  height: "100%",
                                                  objectFit: "cover",
                                                  display: "block",
                                                  pointerEvents: "none",
                                                  userSelect: "none",
                                                }}
                                              />
                                            ) : (
                                              <div style={{ height: "100%", display: "grid", placeItems: "center", color: "#111827", fontSize: 12, fontWeight: 800 }}>
                                                Missing raw panel art
                                              </div>
                                            )}
                                          </div>
                                        );
                                      })}
                                      {(editorPage?.panels || []).flatMap(panel =>
                                        (panel.items || []).flatMap(item => renderWordWindow(panel, item))
                                      )}
                                      {editorTool === "panel" && editorPage?.panels?.map(panel => {
                                        const slot = panel.slot || { x: 0, y: 0, w: 1, h: 1 };
                                        const active = panel.panel_id === selectedLayoutPanel;
                                        return (
                                          <div
                                            key={`layout-${panel.panel_id}`}
                                            onClick={(event) => {
                                              event.stopPropagation();
                                              setSelectedLayoutPanel(panel.panel_id);
                                            }}
                                            onMouseDown={(event) => beginEditorDrag(event, "panel-move", panel)}
                                            title={`Drag ${panel.panel_id}; use the cyan handle to resize`}
                                            style={{
                                              position: "absolute",
                                              left: pct(slot.x),
                                              top: pct(slot.y),
                                              width: pct(slot.w),
                                              height: pct(slot.h),
                                              border: `3px solid ${active ? "#00E5FF" : "rgba(0,229,255,0.45)"}`,
                                              background: active ? "rgba(0,229,255,0.06)" : "rgba(0,0,0,0.01)",
                                              color: "#00E5FF",
                                              fontSize: 10,
                                              fontWeight: 900,
                                              cursor: "move",
                                              textAlign: "left",
                                              padding: 5,
                                              zIndex: 55,
                                              boxSizing: "border-box",
                                            }}
                                          >
                                            {panel.panel_id}
                                            {active && (
                                              <div
                                                onMouseDown={(event) => beginEditorDrag(event, "panel-resize", panel)}
                                                title="Resize panel slot"
                                                style={{
                                                  position: "absolute",
                                                  right: -8,
                                                  bottom: -8,
                                                  width: 16,
                                                  height: 16,
                                                  borderRadius: 4,
                                                  background: "#00E5FF",
                                                  border: "2px solid #071018",
                                                  cursor: "nwse-resize",
                                                }}
                                              />
                                            )}
                                          </div>
                                        );
                                      })}
                                    </>
                                  ) : (
                                    <>
                                      <img
                                        src={`data:image/jpeg;base64,${chapterResult.pages[viewPage].b64}`}
                                        alt={`Page ${viewPage + 1}`}
                                        style={{
                                          width:        "100%",
                                          display:      "block",
                                          borderRadius: 6,
                                          border:       "1px solid #1e1e32",
                                        }}
                                      />
                                      {letteringEditor && (
                                        <div style={{
                                          position: "absolute",
                                          left: 12,
                                          right: 12,
                                          top: 12,
                                          zIndex: 70,
                                          background: "rgba(6,6,16,0.82)",
                                          border: "1px solid rgba(245,158,11,0.55)",
                                          borderRadius: 6,
                                          color: "#FDE68A",
                                          padding: "8px 10px",
                                          fontSize: 12,
                                          fontWeight: 800,
                                        }}>
                                          Raw panel art is missing for this page, so direct word-window editing is disabled here.
                                        </div>
                                      )}
                                    </>
                                  )}
                                  {panelReview && repairPage?.panels?.map(panel => {
                                    const slot = panel.slot || { x: 0, y: 0, w: 1, h: 1 };
                                    const active = panel.panel_id === selectedRepairPanel;
                                    return (
                                      <button
                                        key={`repair-${panel.panel_id}`}
                                        onClick={() => setSelectedRepairPanel(panel.panel_id)}
                                        title={`Fix ${panel.panel_id}`}
                                        style={{
                                          position: "absolute",
                                          left: `${slot.x * 100}%`,
                                          top: `${slot.y * 100}%`,
                                          width: `${slot.w * 100}%`,
                                          height: `${slot.h * 100}%`,
                                          border: `3px solid ${active ? "#00C853" : "rgba(0,200,83,0.55)"}`,
                                          background: active ? "rgba(0,200,83,0.12)" : "rgba(0,0,0,0.04)",
                                          color: "#00C853",
                                          fontSize: 11,
                                          fontWeight: 900,
                                          cursor: "pointer",
                                          textAlign: "left",
                                          padding: 5,
                                        }}
                                      >
                                        {panel.panel_id}
                                      </button>
                                    );
                                  })}
                                </div>
                                {letteringEditor && (
                                  <div style={{
                                    marginTop: 10,
                                    display: "grid",
                                    gridTemplateColumns: "1.1fr 1fr",
                                    gap: 10,
                                    background: "#0d0d18",
                                    border: "1px solid #1e1e32",
                                    borderRadius: 8,
                                    padding: 10,
                                  }}>
                                    <div>
                                      <div style={{ display: "grid", gridTemplateColumns: "repeat(4, 1fr)", gap: 6, marginBottom: 8 }}>
                                        {[
                                          ["text", "Text"],
                                          ["bubble", "Bubble"],
                                          ["tail", "Tail"],
                                          ["panel", "Panel"],
                                        ].map(([id, label]) => (
                                          <button key={id} onClick={() => setEditorTool(id)}
                                            style={{
                                              background: editorTool === id ? "rgba(0,229,255,0.12)" : "#060610",
                                              border: `1px solid ${editorTool === id ? "#00E5FF" : "#1e1e32"}`,
                                              borderRadius: 6,
                                              color: editorTool === id ? "#00E5FF" : "#9ca3af",
                                              padding: "6px 4px",
                                              cursor: "pointer",
                                              fontSize: 11,
                                              fontWeight: 800,
                                            }}>
                                            {label}
                                          </button>
                                        ))}
                                      </div>
                                      <div style={{ fontSize: 10, color: "#6b7280", textTransform: "uppercase", letterSpacing: "0.08em", marginBottom: 6 }}>
                                        {editorTool === "panel" ? "Panels / vignettes" : "Word/context windows"}
                                      </div>
                                      <div style={{ maxHeight: 130, overflowY: "auto", display: "grid", gap: 5 }}>
                                        {editorTool === "panel"
                                          ? (editorPage?.panels || []).map(panel => (
                                            <button
                                              key={`panel-list-${panel.panel_id}`}
                                              onClick={() => setSelectedLayoutPanel(panel.panel_id)}
                                              style={{
                                                textAlign: "left",
                                                background: panel.panel_id === selectedLayoutPanel ? "rgba(0,229,255,0.10)" : "#060610",
                                                border: `1px solid ${panel.panel_id === selectedLayoutPanel ? "#00E5FF" : "#1e1e32"}`,
                                                borderRadius: 6,
                                                color: "#cbd5e1",
                                                padding: "6px 8px",
                                                cursor: "pointer",
                                                fontSize: 11,
                                              }}>
                                              <span style={{ color: "#00E5FF", fontWeight: 900 }}>panel</span>{" "}
                                              {panel.panel_id}
                                            </button>
                                          ))
                                          : (editorPage?.panels || []).flatMap(panel => panel.items || []).map(item => (
                                            <button
                                              key={letteringKey(item)}
                                              onClick={() => {
                                                selectLetteringItem(item);
                                              }}
                                              style={{
                                                textAlign: "left",
                                                background: letteringKey(item) === letteringKey(selectedLetteringItem) ? "rgba(0,229,255,0.10)" : "#060610",
                                                border: `1px solid ${letteringKey(item) === letteringKey(selectedLetteringItem) ? "#00E5FF" : "#1e1e32"}`,
                                                borderRadius: 6,
                                                color: "#cbd5e1",
                                                padding: "6px 8px",
                                                cursor: "pointer",
                                                fontSize: 11,
                                                overflow: "hidden",
                                                textOverflow: "ellipsis",
                                                whiteSpace: "nowrap",
                                              }}
                                            >
                                              <span style={{ color: item.kind === "caption" ? "#6C63FF" : item.kind === "sfx" ? "#FF6B6B" : "#F59E0B", fontWeight: 800 }}>
                                                {item.kind}
                                              </span>{" "}
                                              {item.kind === "dialog" && item.speaker
                                                ? item.speaker
                                                : `${item.panel_id || "panel"} · ${item.kind === "sfx" ? Number(item.index ?? 0) + 1 : "caption"}`}
                                            </button>
                                          ))}
                                      </div>
                                    </div>
                                    <div>
                                      {editorTool === "panel" && selectedLayoutData() ? (
                                        <>
                                          <div style={{ fontSize: 12, color: "#e8e8f0", fontWeight: 800, marginBottom: 8 }}>
                                            Panel {selectedLayoutData().panel.panel_id}
                                          </div>
                                          <div style={{ display: "grid", gridTemplateColumns: "repeat(4, 1fr)", gap: 6 }}>
                                            {["x", "y", "w", "h"].map(k => (
                                              <label key={`panel-${k}`} style={{ fontSize: 10, color: "#6b7280" }}>
                                                {k.toUpperCase()}
                                                <input
                                                  type="number"
                                                  min="0"
                                                  max="1"
                                                  step="0.01"
                                                  value={Number(selectedLayoutData().panel.slot?.[k] ?? 0).toFixed(2)}
                                                  onChange={e => updatePanelSlot({ [k]: Number(e.target.value) })}
                                                  style={{ width: "100%", marginTop: 2, background: "#060610", border: "1px solid #1e1e32",
                                                    borderRadius: 5, color: "#e8e8f0", padding: "4px 5px", fontSize: 11 }}
                                                />
                                              </label>
                                            ))}
                                          </div>
                                          <div style={{ color: "#6b7280", fontSize: 11, lineHeight: 1.35, marginTop: 8 }}>
                                            This recomposes the page with the existing artwork. It does not spend image credits.
                                          </div>
                                        </>
                                          ) : selected ? (
                                        <>
                                          {editorTool === "text" && (
                                            <>
                                              <label style={{ display: "block", fontSize: 10, color: "#6b7280", textTransform: "uppercase", letterSpacing: "0.08em", marginBottom: 5 }}>
                                                Full text
                                              </label>
                                              <textarea
                                                value={selected.item.text || ""}
                                                onChange={e => updateLetteringItem({ text: e.target.value })}
                                                style={{ width: "100%", minHeight: 94, background: "#060610", border: "1px solid #1e1e32",
                                                  borderRadius: 6, color: "#e8e8f0", padding: 8, fontSize: 12, lineHeight: 1.35, resize: "vertical" }}
                                              />
                                              <div style={{ fontSize: 10, color: "#6b7280", textTransform: "uppercase", letterSpacing: "0.08em", margin: "8px 0 5px" }}>
                                                Live word-window preview
                                              </div>
                                              <div style={{
                                                minHeight: 58,
                                                display: "flex",
                                                alignItems: "center",
                                                justifyContent: "center",
                                                textAlign: selected.item.kind === "dialog" ? "center" : "left",
                                                background: selected.item.kind === "caption" ? "#15152b" : "#fff",
                                                color: selected.item.kind === "caption" ? "#f8fafc" : "#111827",
                                                border: selected.item.kind === "caption" ? "1px solid rgba(248,250,252,0.7)" : "2px solid #111827",
                                                borderLeft: selected.item.kind === "caption" ? "5px solid #6C63FF" : undefined,
                                                borderRadius: selected.item.kind === "dialog" ? "52% 48% 50% 46% / 47% 52% 48% 53%" : 3,
                                                padding: "9px 12px",
                                                fontSize: 13,
                                                fontWeight: 850,
                                                lineHeight: selected.item.kind === "dialog" ? 1.12 : 1.22,
                                                textTransform: selected.item.kind === "caption" ? "uppercase" : "none",
                                                overflowWrap: "anywhere",
                                              }}>
                                                {selected.item.text || "Empty"}
                                              </div>
                                              <div style={{ color: "#6b7280", fontSize: 11, lineHeight: 1.35, marginTop: 7 }}>
                                                You can edit here for comfort or click directly inside the word window on the page.
                                              </div>
                                            </>
                                          )}
                                          {editorTool === "bubble" && (
                                            <div style={{ display: "grid", gridTemplateColumns: "repeat(4, 1fr)", gap: 6 }}>
                                              {["x", "y", "w", "h"].map(k => (
                                                <label key={k} style={{ fontSize: 10, color: "#6b7280" }}>
                                                  {k.toUpperCase()}
                                                  <input
                                                    type="number"
                                                    min="0"
                                                    max="1"
                                                    step="0.01"
                                                    value={Number(selected.item.rect?.[k] ?? 0).toFixed(2)}
                                                    onChange={e => updateLetteringItem({ rect: { [k]: Number(e.target.value) } })}
                                                    style={{ width: "100%", marginTop: 2, background: "#060610", border: "1px solid #1e1e32",
                                                      borderRadius: 5, color: "#e8e8f0", padding: "4px 5px", fontSize: 11 }}
                                                  />
                                                </label>
                                              ))}
                                            </div>
                                          )}
                                          {editorTool === "tail" && selected.item.kind === "dialog"
                                            && !["caption", "context", "narrator", "offscreen", "shout", "whisper", "sfx"].includes(String(selected.item.dialog_type || "speech").toLowerCase()) && (
                                            <>
                                              <div style={{ display: "grid", gridTemplateColumns: "repeat(2, 1fr)", gap: 6 }}>
                                                {[
                                                  ["targetX", "Tail X"],
                                                  ["targetY", "Tail Y"],
                                                ].map(([k, label]) => (
                                                  <label key={k} style={{ fontSize: 10, color: "#6b7280" }}>
                                                    {label}
                                                    <input
                                                      type="number"
                                                      min="0"
                                                      max="1"
                                                      step="0.01"
                                                      value={Number(selected.item.tail?.[k] ?? 0).toFixed(2)}
                                                      onChange={e => updateLetteringItem({ tail: { [k]: Number(e.target.value) } })}
                                                      style={{ width: "100%", marginTop: 2, background: "#060610", border: "1px solid #1e1e32",
                                                        borderRadius: 5, color: "#e8e8f0", padding: "4px 5px", fontSize: 11 }}
                                                    />
                                                  </label>
                                                ))}
                                              </div>
                                              <div style={{ color: "#6b7280", fontSize: 11, lineHeight: 1.35, marginTop: 7 }}>
                                                In Tail mode, drag the orange dot at the triangle tip. The bubble and tail base stay fixed.
                                              </div>
                                            </>
                                          )}
                                          {editorTool === "tail" && (selected.item.kind !== "dialog"
                                            || ["caption", "context", "narrator", "offscreen", "shout", "whisper", "sfx"].includes(String(selected.item.dialog_type || "speech").toLowerCase())) && (
                                            <div style={{ color: "#6b7280", fontSize: 12, padding: 10 }}>
                                              Pointy tails are available for normal dialogue bubbles. Context captions, spiky/shout bubbles, SFX, and offscreen voice windows stay tail-less.
                                            </div>
                                          )}
                                          {editorTool !== "text" && (
                                            <div style={{ display: "grid", gridTemplateColumns: "repeat(6, 1fr)", gap: 5, marginTop: 8 }}>
                                            {[
                                              ["←", () => nudgeLetteringItem(-0.02, 0)],
                                              ["→", () => nudgeLetteringItem(0.02, 0)],
                                              ["↑", () => nudgeLetteringItem(0, -0.02)],
                                              ["↓", () => nudgeLetteringItem(0, 0.02)],
                                              ["−", () => nudgeLetteringItem(0, 0, -0.03, -0.02)],
                                              ["+", () => nudgeLetteringItem(0, 0, 0.03, 0.02)],
                                            ].map(([label, fn]) => (
                                              <button key={label} onClick={fn}
                                                style={{ background: "#1e1e32", border: "1px solid #2a2a40", borderRadius: 5,
                                                  color: "#e8e8f0", cursor: "pointer", padding: "4px 0" }}>
                                                {label}
                                              </button>
                                            ))}
                                            </div>
                                          )}
                                          <div style={{ display: "flex", gap: 8, marginTop: 8 }}>
                                            <label style={{ flex: 1, display: "flex", alignItems: "center", gap: 6, color: "#9ca3af", fontSize: 11 }}>
                                              <input
                                                type="checkbox"
                                                checked={editorTool === "tail" && selected.item.kind === "dialog" ? !!selected.item.tail?.hidden : !!selected.item.hidden}
                                                onChange={e => editorTool === "tail" && selected.item.kind === "dialog"
                                                  ? updateLetteringItem({ tail: { hidden: e.target.checked } })
                                                  : updateLetteringItem({ hidden: e.target.checked })}
                                              />
                                              {editorTool === "tail" ? "Hide tail" : "Hide this window"}
                                            </label>
                                          </div>
                                        </>
                                      ) : (
                                        <div style={{ color: "#6b7280", fontSize: 12, padding: 10 }}>
                                          Select a word/context window or panel to edit.
                                        </div>
                                      )}
                                      {(editorTool === "panel" && selectedLayoutData()) && (
                                        <div style={{ display: "grid", gridTemplateColumns: "repeat(6, 1fr)", gap: 5, marginTop: 8 }}>
                                          {[
                                            ["←", () => nudgePanelSlot(-0.02, 0)],
                                            ["→", () => nudgePanelSlot(0.02, 0)],
                                            ["↑", () => nudgePanelSlot(0, -0.02)],
                                            ["↓", () => nudgePanelSlot(0, 0.02)],
                                            ["−", () => nudgePanelSlot(0, 0, -0.03, -0.02)],
                                            ["+", () => nudgePanelSlot(0, 0, 0.03, 0.02)],
                                          ].map(([label, fn]) => (
                                            <button key={`panel-${label}`} onClick={fn}
                                              style={{ background: "#1e1e32", border: "1px solid #2a2a40", borderRadius: 5,
                                                color: "#e8e8f0", cursor: "pointer", padding: "4px 0" }}>
                                              {label}
                                            </button>
                                          ))}
                                        </div>
                                      )}
                                      <button
                                        onClick={saveLetteringOverrides}
                                        disabled={letteringSaving}
                                        style={{ marginTop: 8, width: "100%", background: "rgba(0,200,83,0.12)", border: "1px solid rgba(0,200,83,0.35)",
                                          borderRadius: 6, color: "#00C853", cursor: "pointer", padding: "8px 12px",
                                          fontSize: 12, fontWeight: 800, opacity: letteringSaving ? 0.6 : 1 }}>
                                        {letteringSaving ? "Saving..." : "Save page"}
                                      </button>
                                    </div>
                                  </div>
                                )}
                                {panelReview && (
                                  <div style={{
                                    marginTop: 10,
                                    display: "grid",
                                    gridTemplateColumns: "1fr 1.1fr",
                                    gap: 10,
                                    background: "#0d0d18",
                                    border: "1px solid rgba(0,200,83,0.30)",
                                    borderRadius: 8,
                                    padding: 10,
                                  }}>
                                    <div>
                                      <div style={{ fontSize: 10, color: "#00C853", textTransform: "uppercase", letterSpacing: "0.08em", marginBottom: 6, fontWeight: 900 }}>
                                        Panel repair
                                      </div>
                                      <div style={{ maxHeight: 168, overflowY: "auto", display: "grid", gap: 5 }}>
                                        {(repairPage?.panels || []).map(panel => (
                                          <button
                                            key={panel.panel_id}
                                            onClick={() => setSelectedRepairPanel(panel.panel_id)}
                                            style={{
                                              textAlign: "left",
                                              background: panel.panel_id === selectedRepairPanel ? "rgba(0,200,83,0.10)" : "#060610",
                                              border: `1px solid ${panel.panel_id === selectedRepairPanel ? "#00C853" : "#1e1e32"}`,
                                              borderRadius: 6,
                                              color: "#cbd5e1",
                                              padding: "6px 8px",
                                              cursor: "pointer",
                                              fontSize: 11,
                                            }}
                                          >
                                            <span style={{ color: "#00C853", fontWeight: 900 }}>{panel.panel_id}</span>{" "}
                                            <span style={{ color: "#9ca3af" }}>{(panel.spec?.visible_cast || []).join(", ") || "environment"}</span>
                                          </button>
                                        ))}
                                      </div>
                                    </div>
                                    <div>
                                      {repairSelected ? (
                                        <>
                                          <div style={{ fontSize: 11, color: "#9ca3af", lineHeight: 1.45, marginBottom: 8 }}>
                                            <div><b style={{ color: "#e8e8f0" }}>{repairSelected.panel.panel_id}</b> · {(repairSelected.panel.spec?.shot_type || "panel")} · {(repairSelected.panel.spec?.layout_importance || "normal")}</div>
                                            <div>{repairSelected.panel.spec?.action || "No action summary available."}</div>
                                          </div>
                                          <select
                                            value={panelRepairType}
                                            onChange={e => setPanelRepairType(e.target.value)}
                                            style={{ width: "100%", background: "#060610", border: "1px solid #1e1e32",
                                              borderRadius: 6, color: "#e8e8f0", padding: "7px 8px", fontSize: 12, marginBottom: 7 }}
                                          >
                                            {(panelReview.repair_options || []).map(opt => (
                                              <option key={opt.value} value={opt.value}>{opt.label}</option>
                                            ))}
                                          </select>
                                          <textarea
                                            value={panelRepairText}
                                            onChange={e => setPanelRepairText(e.target.value)}
                                            placeholder="Describe what the fixed artwork should show."
                                            style={{ width: "100%", minHeight: 70, background: "#060610", border: "1px solid #1e1e32",
                                              borderRadius: 6, color: "#e8e8f0", padding: 8, fontSize: 12, resize: "vertical" }}
                                          />
                                          <div style={{ display: "grid", gridTemplateColumns: "1fr auto", gap: 8, alignItems: "center", marginTop: 8 }}>
                                            <select
                                              value={panelRepairQuality}
                                              onChange={e => setPanelRepairQuality(e.target.value)}
                                              style={{ background: "#060610", border: "1px solid #1e1e32",
                                                borderRadius: 6, color: "#e8e8f0", padding: "7px 8px", fontSize: 12 }}
                                            >
                                              <option value="default">Default chapter renderer</option>
                                              <option value="low">Low cost</option>
                                              <option value="medium">Medium</option>
                                              <option value="high">High fidelity repair</option>
                                            </select>
                                            <div style={{ fontSize: 11, color: "#6b7280" }}>
                                              Est. ${panelRepairQuality === "high" ? "0.211" : panelRepairQuality === "medium" ? "0.053" : "0.006"}
                                            </div>
                                          </div>
                                          <button
                                            onClick={submitPanelRepair}
                                            disabled={panelRepairSaving}
                                            style={{ marginTop: 8, width: "100%", background: "rgba(0,200,83,0.12)",
                                              border: "1px solid rgba(0,200,83,0.35)", borderRadius: 6,
                                              color: "#00C853", cursor: "pointer", padding: "8px 12px",
                                              fontSize: 12, fontWeight: 900, opacity: panelRepairSaving ? 0.6 : 1 }}
                                          >
                                            {panelRepairSaving ? "Repairing..." : "Rerender selected panel"}
                                          </button>
                                        </>
                                      ) : (
                                        <div style={{ color: "#6b7280", fontSize: 12, padding: 10 }}>
                                          Select a panel on the page to repair.
                                        </div>
                                      )}
                                    </div>
                                  </div>
                                )}
                              </>
                            );
                          })()}
                          {chapterResult.preview_mode === "storyboard" && chapterResult.pages[viewPage]?.issues?.length > 0 && (
                            <div style={{
                              marginTop: 10,
                              background: "rgba(245,158,11,0.08)",
                              border: "1px solid rgba(245,158,11,0.28)",
                              borderRadius: 8,
                              padding: "10px 12px",
                              color: "#F59E0B",
                              fontSize: 11,
                              lineHeight: 1.5,
                            }}>
                              {chapterResult.pages[viewPage].issues.map(item => (
                                <div key={item.panel_id} style={{ marginBottom: 4 }}>
                                  <span style={{ fontWeight: 800 }}>{item.panel_id}</span>
                                  <span style={{ color: "#9ca3af" }}> · {item.issues.join(" · ")}</span>
                                </div>
                              ))}
                            </div>
                          )}
                        </>
                      )}
                    </motion.div>
                  )}

                  {/* Generate / Regenerate button */}
                  {ch.status !== "completed" && !chapterLoading && (
                    <>
                      <CreditCostPreview credits={creditCost}
                        label={`Chapter ${ch.chapter_number} · ${activeProject.tier}`} />
                      <PrimaryButton
                        onClick={() => generateChapter(activeChapter)}
                        loading={chapterLoading}
                        style={{ width: "100%", justifyContent: "center" }}>
                        📖 Generate Chapter {ch.chapter_number} — {creditCost} credits
                      </PrimaryButton>
                      <button
                        onClick={() => openChapterEditor(activeChapter, "text")}
                        style={{ width: "100%", marginTop: 8, background: "rgba(0,200,83,0.10)",
                          border: "1px solid rgba(0,200,83,0.32)", borderRadius: 8,
                          padding: "10px 12px", color: "#00C853", fontSize: 12,
                          fontWeight: 800, cursor: "pointer" }}>
                        Open final page editor
                      </button>
                      <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 8, marginTop: 8 }}>
                        <motion.button
                          whileHover={{ scale: 1.02 }}
                          onClick={() => previewChapter(activeChapter, true)}
                          style={{
                            background: "#0d0d18",
                            border: "1px solid rgba(0,229,255,0.32)",
                            borderRadius: 8,
                            padding: "10px 12px",
                            color: "#00E5FF",
                            fontSize: 12,
                            fontWeight: 700,
                            cursor: "pointer",
                          }}>
                          Fast Preview · cached plan
                        </motion.button>
                        <motion.button
                          whileHover={{ scale: 1.02 }}
                          onClick={() => previewChapter(activeChapter, false)}
                          style={{
                            background: "#0d0d18",
                            border: "1px solid rgba(245,158,11,0.36)",
                            borderRadius: 8,
                            padding: "10px 12px",
                            color: "#F59E0B",
                            fontSize: 12,
                            fontWeight: 700,
                            cursor: "pointer",
                          }}>
                          Fresh Plan Preview
                        </motion.button>
                      </div>
                    </>
                  )}

                  {ch.status === "completed" && !chapterLoading && (
                    <>
                      <CreditCostPreview credits={creditCost}
                        label={`Regenerate chapter ${ch.chapter_number} · ${activeProject.tier}`} />
                      <motion.button
                        whileHover={{ scale: 1.02 }}
                        onClick={() => regenerateChapter(activeChapter)}
                        style={{
                          width: "100%",
                          marginTop: 8,
                          background: "rgba(108,99,255,0.12)",
                          border: "1px solid rgba(108,99,255,0.35)",
                          borderRadius: 8,
                          padding: "10px 14px",
                          color: "#6C63FF",
                          fontSize: 12,
                          fontWeight: 700,
                          cursor: "pointer",
                        }}>
                        ↻ Regenerate Chapter {ch.chapter_number}
                      </motion.button>
                      <button
                        onClick={() => openChapterEditor(activeChapter, "text")}
                        style={{ width: "100%", marginTop: 8, background: "rgba(0,200,83,0.10)",
                          border: "1px solid rgba(0,200,83,0.32)", borderRadius: 8,
                          padding: "10px 12px", color: "#00C853", fontSize: 12,
                          fontWeight: 800, cursor: "pointer" }}>
                        Open final page editor
                      </button>
                      <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 8, marginTop: 8 }}>
                        <motion.button
                          whileHover={{ scale: 1.02 }}
                          onClick={() => previewChapter(activeChapter, true)}
                          style={{
                            background: "#0d0d18",
                            border: "1px solid rgba(0,229,255,0.32)",
                            borderRadius: 8,
                            padding: "10px 12px",
                            color: "#00E5FF",
                            fontSize: 12,
                            fontWeight: 700,
                            cursor: "pointer",
                          }}>
                          Fast Preview · cached plan
                        </motion.button>
                        <motion.button
                          whileHover={{ scale: 1.02 }}
                          onClick={() => previewChapter(activeChapter, false)}
                          style={{
                            background: "#0d0d18",
                            border: "1px solid rgba(245,158,11,0.36)",
                            borderRadius: 8,
                            padding: "10px 12px",
                            color: "#F59E0B",
                            fontSize: 12,
                            fontWeight: 700,
                            cursor: "pointer",
                          }}>
                          Fresh Plan Preview
                        </motion.button>
                      </div>
                    </>
                  )}

                  {ch.status === "completed" && !chapterResult && (
                    <div style={{ padding: 16, background: "rgba(0,200,83,0.08)",
                      border: "1px solid #00C853", borderRadius: 10,
                      textAlign: "center", color: "#00C853", fontSize: 13 }}>
                      ✓ Chapter completed — {ch.total_pages} pages · {ch.generated_panels} panels
                    </div>
                  )}

                  {ch.status === "failed" && (
                    <div style={{ padding: 12, background: "rgba(255,107,107,0.08)",
                      border: "1px solid #FF6B6B", borderRadius: 8,
                      color: "#FF6B6B", fontSize: 12, marginTop: 10 }}>
                      ⚠ Generation failed. Check server logs.
                      <br />
                      <span style={{ color: "#6b7280" }}>{ch.error?.slice(0, 120)}</span>
                    </div>
                  )}
                </>
              );
            })()}
          </Card>
        </div>
      </div>
    );
  }

  // ── Render: project list + new project form ───────────────────────────────
  return (
    <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 20 }}>

      {/* Left: setup form */}
      <Card>
        <div style={{ fontSize: 13, color: "#6b7280", marginBottom: 16, lineHeight: 1.6 }}>
          Upload a book or story and the AI will turn it into a full illustrated visual novel.
          It builds a character bible, plans every panel, generates artwork, and composites
          speech bubbles — page by page, with continuity across the whole story.
        </div>

        <label style={labelStyle}>Book Title</label>
        <input value={title} onChange={e => setTitle(e.target.value)}
          placeholder="Leave blank to use filename"
          style={{ ...inputStyle, marginBottom: 12 }} />

        {/* Style picker — 4 options */}
        <label style={labelStyle}>Style</label>
        <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 8, marginBottom: 14 }}>
          {[
            { id: "manga",          label: "Manga",          sub: "Japanese · page layout · ink style",           color: "#6C63FF" },
            { id: "manhwa",         label: "Manhwa",         sub: "Korean webtoon · vertical strips · vibrant",   color: "#00E5FF" },
            { id: "comic_book",     label: "Comic Book",     sub: "American · bold dynamic · Marvel/DC style",    color: "#FF6B6B" },
            { id: "childrens_book", label: "Children's Book", sub: "Warm whimsical · storybook illustration",     color: "#00C853" },
          ].map(s => {
            const active = style === s.id;
            return (
              <motion.button key={s.id} whileHover={{ scale: 1.02 }}
                onClick={() => setStyle(s.id)}
                style={{
                  background: active ? `${s.color}15` : "#0d0d18",
                  border: `1px solid ${active ? s.color : "#1e1e32"}`,
                  borderRadius: 10, padding: "10px 12px",
                  cursor: "pointer", textAlign: "left",
                }}>
                <div style={{ fontSize: 12, fontWeight: 700,
                  color: active ? s.color : "#e8e8f0", marginBottom: 3 }}>
                  {s.label}
                </div>
                <div style={{ fontSize: 10, color: "#6b7280" }}>{s.sub}</div>
              </motion.button>
            );
          })}
        </div>

        {/* Color mode toggle */}
        <label style={labelStyle}>Color Mode</label>
        <div style={{ display: "flex", gap: 8, marginBottom: 14 }}>
          {[
            { id: "color", label: "Full Color", icon: "🎨" },
            { id: "bw",    label: "Black & White", icon: "🖤" },
          ].map(m => {
            const active = colorMode === m.id;
            return (
              <motion.button key={m.id} whileHover={{ scale: 1.02 }}
                onClick={() => setColorMode(m.id)}
                style={{
                  flex: 1, background: active ? "rgba(108,99,255,0.12)" : "#0d0d18",
                  border: `1px solid ${active ? "#6C63FF" : "#1e1e32"}`,
                  borderRadius: 10, padding: "10px 12px",
                  cursor: "pointer", textAlign: "center",
                }}>
                <span style={{ fontSize: 14 }}>{m.icon}</span>
                <div style={{ fontSize: 11, fontWeight: active ? 700 : 400,
                  color: active ? "#e8e8f0" : "#6b7280", marginTop: 2 }}>
                  {m.label}
                </div>
              </motion.button>
            );
          })}
        </div>

        {/* Quality tier */}
        <QualityTierSelector tiers={MANGA_TIERS} selected={tier} onSelect={setTier} />

        <label style={labelStyle}>Planning Profile</label>
        <div style={{ display: "grid", gridTemplateColumns: "repeat(3, minmax(0, 1fr))", gap: 8, marginBottom: 10 }}>
          {[
            { id: "preview", label: "Preview", sub: "cache + mini" },
            { id: "balanced", label: "Balanced", sub: "DeepSeek V4" },
            { id: "premium", label: "Premium", sub: "GPT-5.4" },
          ].map(p => {
            const active = planningProfile === p.id;
            return (
              <button key={p.id} onClick={() => setPlanningProfile(p.id)}
                style={{
                  background: active ? "rgba(0,229,255,0.10)" : "#0d0d18",
                  border: `1px solid ${active ? "#00E5FF" : "#1e1e32"}`,
                  borderRadius: 8,
                  padding: "8px 7px",
                  cursor: "pointer",
                  color: active ? "#e8e8f0" : "#9ca3af",
                  textAlign: "left",
                }}>
                <div style={{ fontSize: 11, fontWeight: 800 }}>{p.label}</div>
                <div style={{ fontSize: 9, color: "#6b7280", marginTop: 2 }}>{p.sub}</div>
              </button>
            );
          })}
        </div>
        <label style={labelStyle}>Planning Budget Cap ($)</label>
        <input
          type="number"
          min="0"
          step="0.05"
          value={planningBudgetUsd}
          onChange={e => setPlanningBudgetUsd(e.target.value)}
          placeholder="0.75"
          style={{
            width: "100%",
            boxSizing: "border-box",
            background: "#0d0d18",
            border: "1px solid #1e1e32",
            borderRadius: 8,
            padding: "9px 10px",
            color: "#e8e8f0",
            fontSize: 12,
            marginBottom: 14,
          }}
        />

        {/* File upload */}
        <label style={labelStyle}>Upload Book (.txt, .pdf, or .docx)</label>
        <input type="file" accept=".txt,.md,.pdf,.docx"
          onChange={e => { setFile(e.target.files[0]); setAnalysis(null); }}
          style={{ color: "#9ca3af", fontSize: 13, marginBottom: 16, display: "block" }} />

        {/* Cost warning */}
        <div style={{ background: "rgba(245,158,11,0.08)", border: "1px solid rgba(245,158,11,0.3)",
          borderRadius: 8, padding: "8px 12px", fontSize: 11, color: "#F59E0B", marginBottom: 14 }}>
          ⚠ Project creation builds the character bible (~$0.03, one-time).
          Chapters are charged individually when you generate them.
        </div>

        <PrimaryButton onClick={analyseBook} loading={analysing}
          disabled={!file} style={{ width: "100%", justifyContent: "center", marginBottom: 10 }}>
          📖 Analyse Book
        </PrimaryButton>

        {/* Analysis result */}
        {analysis && (
          <motion.div initial={{ opacity: 0 }} animate={{ opacity: 1 }}
            style={{ marginTop: 12, padding: 16, background: "#0d0d18",
              border: "1px solid #1e1e32", borderRadius: 10 }}>
            <div style={{ fontSize: 13, color: "#e8e8f0", fontWeight: 700, marginBottom: 10 }}>
              Analysis complete
            </div>
            {[
              ["Chapters",       analysis.total_chapters],
              ["Total words",    analysis.total_words?.toLocaleString()],
              ["Est. panels",    analysis.estimated_panels],
              ["Est. pages",     analysis.estimated_pages || "—"],
              ["Cost est.",      `$${analysis.cost_usd} (${analysis.credits} credits)`],
              ["Planning",       `${planningProfile} · cap $${planningBudgetUsd || "off"}`],
              ["Image API",      tier === "budget" ? "gpt-image-2 low" : tier === "standard" ? "gpt-image-1.5 medium" : "gpt-image-2 high"],
            ].map(([k, v]) => (
              <div key={k} style={{ display: "flex", justifyContent: "space-between",
                fontSize: 12, color: "#9ca3af", marginBottom: 4 }}>
                <span>{k}</span>
                <span style={{ color: "#e8e8f0" }}>{v}</span>
              </div>
            ))}

            {analysis.chapter_previews?.length > 0 && (
              <div style={{ marginTop: 10 }}>
                <div style={{ fontSize: 11, color: "#6b7280", marginBottom: 6,
                  textTransform: "uppercase", letterSpacing: "0.06em" }}>
                  Chapter breakdown
                </div>
                {analysis.chapter_previews.map(ch => (
                  <div key={ch.chapter_number} style={{ fontSize: 11, color: "#6b7280",
                    marginBottom: 4, paddingLeft: 8,
                    borderLeft: "2px solid #1e1e32" }}>
                    <span style={{ color: "#9ca3af", fontWeight: 600 }}>Ch.{ch.chapter_number}</span>
                    <span style={{ color: "#6C63FF", marginLeft: 6 }}>
                      {ch.word_count} words · {ch.estimated_panels || "?"} panels · {ch.estimated_pages || "?"} pages
                    </span>
                  </div>
                ))}
              </div>
            )}

            <PrimaryButton onClick={createProject} loading={creating}
              style={{ width: "100%", justifyContent: "center", marginTop: 14 }}>
              ✦ Create Manga Project
            </PrimaryButton>
          </motion.div>
        )}
      </Card>

      {/* Right: existing projects */}
      <Card>
        <div style={{ fontSize: 11, color: "#6b7280", textTransform: "uppercase",
          letterSpacing: "0.08em", marginBottom: 12, fontWeight: 700 }}>
          Your projects
        </div>

        {projects.length === 0 ? (
          <div style={{ color: "#4a4a6a", fontSize: 13, textAlign: "center",
            paddingTop: 30 }}>
            No manga projects yet
          </div>
        ) : (
          projects.map(p => (
            <motion.div key={p.project_id}
              whileHover={{ scale: 1.005 }}
              style={{ padding: "12px 14px", borderRadius: 10, cursor: "pointer",
                marginBottom: 8, background: "#0d0d18",
                border: "1px solid #1e1e32", transition: "border 0.15s" }}
              onClick={() => {
                axios.get(`${API}/api/manga/project/${USER_ID}/${p.project_id}`)
                  .then(r => { setActiveProject(r.data); setChapterResult(null); })
                  .catch(() => {});
              }}>
              <div style={{ display: "flex", justifyContent: "space-between",
                alignItems: "flex-start" }}>
                <div>
                  <div style={{ fontSize: 13, fontWeight: 700, color: "#e8e8f0" }}>
                    {p.title}
                  </div>
                  <div style={{ fontSize: 11, color: "#6b7280", marginTop: 2 }}>
                    {p.style?.toUpperCase()} · {p.tier} · {p.total_chapters} chapters
                  </div>
                </div>
                <div style={{ display: "flex", gap: 6, alignItems: "center" }}>
                  <span style={{ fontSize: 11, color: "#00C853", fontWeight: 700 }}>
                    {p.progress_pct}%
                  </span>
                  <motion.button
                    whileHover={{ scale: 1.1 }}
                    onClick={e => { e.stopPropagation(); deleteProject(p.project_id); }}
                    style={{ background: "none", border: "none", color: "#4a4a6a",
                      cursor: "pointer", fontSize: 14, padding: "2px 4px" }}>
                    ✕
                  </motion.button>
                </div>
              </div>
              {/* Mini progress bar */}
              <div style={{ height: 2, background: "#1e1e32", borderRadius: 1,
                marginTop: 8, overflow: "hidden" }}>
                <div style={{ height: "100%", width: `${p.progress_pct}%`,
                  background: p.style === "manhwa"
                    ? "linear-gradient(90deg,#00E5FF,#6C63FF)"
                    : "linear-gradient(90deg,#6C63FF,#FF6B6B)",
                  borderRadius: 1 }} />
              </div>
              <div style={{ fontSize: 10, color: "#4a4a6a", marginTop: 4 }}>
                {p.completed_chapters}/{p.total_chapters} chapters ·
                ${p.cost_spent_usd?.toFixed(2)} spent
              </div>
            </motion.div>
          ))
        )}
      </Card>
    </div>
  );
}

// ── App Root ──────────────────────────────────────────────────────────────────
export default function App() {
  const [activeTab, setActiveTab] = useState("diagram");
  const [planKey, setPlanKey] = useState("free");
  const [credits, setCredits] = useState({ total_used: 0 });
  const [devMode, setDevMode] = useState(false);

  const plan = PLANS[planKey] || PLANS['free'];

  const onUseCredit = useCallback((kind, creditCost = 10) => {
    if (devMode) {
      setCredits(c => ({ ...c, total_used: (c.total_used || 0) + creditCost }));
      return true;
    }
    const total = plan.credits_total || 0;
    const used = credits.total_used || 0;
    if (total !== 99999 && used + creditCost > total) {
      alert(`Not enough credits! This action costs ${creditCost} credits. You have ${total - used} remaining.`);
      return false;
    }
    setCredits(c => ({ ...c, total_used: (c.total_used || 0) + creditCost }));
    return true;
  }, [credits, plan, devMode]);

  const onChangePlan = async (key) => {
    if (key === "free") {
      setPlanKey("free");
      setCredits({ total_used: 0 });
      return;
    }
    // Call Stripe checkout
    try {
      const { data } = await axios.post(`${API}/api/stripe/checkout`, {
        plan: key,
        user_email: "test@pyxeloracle.com",
        success_url: window.location.origin + "?plan=" + key + "&success=true",
        cancel_url: window.location.origin + "?cancelled=true",
      });
      if (data.checkout_url) {
        window.location.href = data.checkout_url;
      }
    } catch (e) {
      const msg = e?.response?.data?.detail || e.message;
      if (msg && msg.includes('not yet available')) {
        alert('Starter plan coming soon! Check back shortly.');
      } else {
        alert('Checkout failed: ' + msg);
      }
    }
  };

  // Handle return from Stripe checkout
  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    const plan = params.get("plan");
    const success = params.get("success");
    const tab = params.get("tab");
    if (tab && TABS.some(t => t.id === tab)) {
      setActiveTab(tab);
    } else if (params.get("mangaProject")) {
      setActiveTab("manga");
    }
    if (plan && success) {
      setPlanKey(plan);
      setCredits({ total_used: 0 });
      // Clean URL
      window.history.replaceState({}, "", window.location.pathname);
    }
  }, []);

  return (
    <div style={{ minHeight: "100vh", background: "#0a0a0f", color: "#e8e8f0", fontFamily: "'Inter', 'Segoe UI', sans-serif", position: "relative", overflow: "hidden" }}>
      {/* Background orbs */}
      <GlowOrb x="15%" y="20%" color="#6C63FF" size={500} />
      <GlowOrb x="80%" y="70%" color="#00E5FF" size={400} />
      <GlowOrb x="50%" y="50%" color="#FF6B6B" size={300} />

      {/* Sidebar */}
      <div style={{
        position: "fixed", left: 0, top: 0, bottom: 0, width: 220,
        background: "#0d0d18", borderRight: "1px solid #1e1e32",
        display: "flex", flexDirection: "column", zIndex: 10, padding: "24px 0",
      }}>
        {/* Logo */}
        <div style={{ padding: "0 20px 24px" }}>
          <div style={{
            fontSize: 20, fontWeight: 900, letterSpacing: "-0.5px",
            background: "linear-gradient(135deg, #6C63FF, #00E5FF, #FF6B6B)",
            WebkitBackgroundClip: "text", WebkitTextFillColor: "transparent",
          }}>
            Pyxel Oracle
          </div>
          <div style={{ fontSize: 10, color: "#3a3a50", textTransform: "uppercase", letterSpacing: "0.15em", marginTop: 2 }}>
            AI Visual Suite
          </div>
        </div>

        {/* Nav */}
        <nav style={{ flex: 1 }}>
          {TABS.map(tab => {
            const active = activeTab === tab.id;
            return (
              <motion.button
                key={tab.id}
                whileHover={{ x: 4 }}
                onClick={() => setActiveTab(tab.id)}
                style={{
                  display: "flex", alignItems: "center", gap: 10,
                  width: "100%", padding: "10px 20px", background: "none", border: "none",
                  color: active ? "#e8e8f0" : "#6b7280", cursor: "pointer",
                  fontSize: 13, fontWeight: active ? 700 : 400, textAlign: "left",
                  borderLeft: active ? "2px solid #6C63FF" : "2px solid transparent",
                  transition: "all 0.15s",
                }}
              >
                <span style={{ fontSize: 16 }}>{tab.icon}</span>
                {tab.label}
              </motion.button>
            );
          })}
        </nav>

        {/* Plan & credits */}
        <div style={{ padding: "20px 16px", borderTop: "1px solid #1e1e32" }}>
          <div style={{ display: "flex", alignItems: "center", gap: 8, marginBottom: 12 }}>
            <span style={{
              background: `${plan.color}20`, border: `1px solid ${plan.color}`,
              borderRadius: 6, padding: "2px 8px", fontSize: 11, fontWeight: 700, color: plan.color,
            }}>{plan.label}</span>
            <span style={{ fontSize: 11, color: "#6b7280" }}>{plan.price}{plan.monthly ? "/mo" : " lifetime"}</span>
          </div>
          <CreditBar used={credits.total_used || 0} total={plan.credits_total || 50} color={plan.color} label="Credits" />
          <div style={{ fontSize: 10, color: "#3a3a50", marginTop: 4 }}>
            {plan.monthly ? "Resets monthly" : "Lifetime — never renews"}
          </div>
          <label style={{ display: "flex", alignItems: "center", gap: 6, marginTop: 10,
            fontSize: 10, color: devMode ? "#F59E0B" : "#3a3a50", cursor: "pointer", userSelect: "none" }}>
            <input type="checkbox" checked={devMode} onChange={e => setDevMode(e.target.checked)}
              style={{ accentColor: "#F59E0B" }} />
            {devMode ? "🔓 Dev mode — unlimited credits" : "🔒 Dev mode"}
          </label>
        </div>
      </div>

      {/* Main content */}
      <div style={{ marginLeft: 220, padding: "32px 32px 32px", minHeight: "100vh" }}>
        <AnimatePresence mode="wait">
          <motion.div
            key={activeTab}
            initial={{ opacity: 0, y: 8 }}
            animate={{ opacity: 1, y: 0 }}
            exit={{ opacity: 0, y: -8 }}
            transition={{ duration: 0.2 }}
          >
            {activeTab === "diagram" && <DiagramTab plan={plan} credits={credits} onUseCredit={onUseCredit} />}
            {activeTab === "refine"  && <RefineTab onUseCredit={onUseCredit} />}
            {activeTab === "image"   && <ImageTab onUseCredit={onUseCredit} />}
            {activeTab === "video"   && <VideoTab plan={plan} onUseCredit={onUseCredit} />}
            {activeTab === "music"   && <MusicTab onUseCredit={onUseCredit} />}
            {activeTab === "plans"   && <PlansTab currentPlan={planKey} onChangePlan={onChangePlan} />}
            {activeTab === "book"    && <BookTab onUseCredit={onUseCredit} />}
            {activeTab === "manga"   && <MangaTab onUseCredit={onUseCredit} />}
            {activeTab === "mirror" && <VoiceMirrorTab onUseCredit={onUseCredit} />}
            {activeTab === "virtualenv" && <VirtualEnvTab onUseCredit={onUseCredit} />}
          </motion.div>
        </AnimatePresence>
      </div>
    </div>
  );
}
