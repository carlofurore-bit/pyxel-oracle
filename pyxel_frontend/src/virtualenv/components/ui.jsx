import { motion } from "framer-motion";

// ── Lightweight UI primitives matching App.jsx ───────────────────────────────
// These mirror the host app's components so the virtualenv folder is self-contained.

export function Card({ children, style = {} }) {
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

export function Spinner({ size = 20 }) {
  return (
    <motion.div
      animate={{ rotate: 360 }}
      transition={{ duration: 1, repeat: Infinity, ease: "linear" }}
      style={{
        width: size, height: size, borderRadius: "50%",
        border: "2px solid rgba(108,99,255,0.2)",
        borderTopColor: "#6C63FF",
        display: "inline-block",
      }}
    />
  );
}

export function PrimaryButton({ children, onClick, loading, disabled, style = {} }) {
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

export function CreditCostPreview({ credits, label }) {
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
