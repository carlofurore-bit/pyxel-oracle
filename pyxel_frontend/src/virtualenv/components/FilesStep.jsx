import { useState, useRef } from "react";
import { motion } from "framer-motion";
import { Card } from "./ui";
import { FILE_CATEGORIES, PRESET_DEFAULTS, labelStyle, inputStyle } from "../constants";

const FILE_ICONS = { pdf: "📕", csv: "📊", json: "🔧", xlsx: "📊", docx: "📝" };
function getFileIcon(name) {
  return FILE_ICONS[name.split(".").pop().toLowerCase()] || "📄";
}

export default function FilesStep({
  envPreset,
  categoryFiles, setCategoryFiles,
  categoryOverrides, setCategoryOverrides,
}) {
  const [expandedCat, setExpandedCat] = useState(null);
  const [dragCat, setDragCat] = useState(null);
  const fileInputRef = useRef(null);
  const activeCatRef = useRef(null);

  const defaults = PRESET_DEFAULTS[envPreset] || {};

  const handleFiles = (catId, e) => {
    e.preventDefault();
    setDragCat(null);
    const files = Array.from(e.dataTransfer?.files || e.target?.files || []);
    const newFiles = files.map(f => ({
      name: f.name, size: f.size, type: f.type || "unknown",
      file: f, id: Date.now() + Math.random(),
    }));
    setCategoryFiles(prev => ({
      ...prev,
      [catId]: [...(prev[catId] || []), ...newFiles],
    }));
    if (e.target?.value) e.target.value = "";
  };

  const removeFile = (catId, fileId) => {
    setCategoryFiles(prev => ({
      ...prev,
      [catId]: (prev[catId] || []).filter(f => f.id !== fileId),
    }));
  };

  const toggleOverride = (catId) => {
    setCategoryOverrides(prev => ({
      ...prev,
      [catId]: prev[catId] === "replace" ? "add" : prev[catId] === "add" ? "none" : "replace",
    }));
  };

  const getOverrideLabel = (catId) => {
    const mode = categoryOverrides[catId] || "none";
    if (mode === "replace") return "Replace defaults";
    if (mode === "add") return "Add to defaults";
    return "Use defaults only";
  };

  const hasDefault = (catId) => !!(defaults[catId] && defaults[catId].trim());

  return (
    <div>
      <div style={{ marginBottom: 16 }}>
        <div style={{ fontSize: 15, fontWeight: 700, color: "#e8e8f0", marginBottom: 4 }}>
          Context Files by Category
        </div>
        <div style={{ fontSize: 12, color: "#6b7280", lineHeight: 1.5 }}>
          {envPreset !== "custom" ? (
            <>Each category has <span style={{ color: "#6C63FF", fontWeight: 600 }}>rich default data</span> pre-loaded
            for the <span style={{ color: "#00E5FF", fontWeight: 600 }}>{envPreset}</span> preset. Upload your own files to add to or replace them.</>
          ) : (
            <>Upload files for each category to give agents context about your custom environment.</>
          )}
        </div>
      </div>

      <div style={{ display: "grid", gap: 10 }}>
        {FILE_CATEGORIES.map(cat => {
          const isExpanded = expandedCat === cat.id;
          const files = categoryFiles[cat.id] || [];
          const hasDef = hasDefault(cat.id);
          const overrideMode = categoryOverrides[cat.id] || "none";
          const isDragTarget = dragCat === cat.id;
          const defText = defaults[cat.id] || "";
          const defLines = defText ? defText.split("\n").length : 0;

          return (
            <Card key={cat.id} style={{ padding: 0, overflow: "hidden" }}>
              {/* Header */}
              <motion.div
                whileHover={{ backgroundColor: "rgba(108,99,255,0.04)" }}
                onClick={() => setExpandedCat(isExpanded ? null : cat.id)}
                style={{
                  padding: "12px 16px", cursor: "pointer",
                  display: "flex", alignItems: "center", gap: 10,
                  borderBottom: isExpanded ? "1px solid #1e1e32" : "none",
                }}>
                <span style={{ fontSize: 16 }}>{cat.label.split(" ")[0]}</span>
                <div style={{ flex: 1 }}>
                  <div style={{ fontSize: 13, fontWeight: 700, color: "#e8e8f0" }}>
                    {cat.label.slice(2).trim()}
                  </div>
                  <div style={{ fontSize: 11, color: "#6b7280" }}>{cat.desc}</div>
                </div>
                {/* Status badges */}
                {hasDef && (
                  <span style={{
                    fontSize: 10, padding: "2px 6px", borderRadius: 4,
                    background: "rgba(0,229,255,0.1)", color: "#00E5FF", fontWeight: 600,
                  }}>
                    {defLines} lines default
                  </span>
                )}
                {files.length > 0 && (
                  <span style={{
                    fontSize: 10, padding: "2px 6px", borderRadius: 4,
                    background: "rgba(108,99,255,0.1)", color: "#6C63FF", fontWeight: 600,
                  }}>
                    +{files.length} file{files.length > 1 ? "s" : ""}
                  </span>
                )}
                <span style={{ fontSize: 12, color: "#3a3a50", transform: isExpanded ? "rotate(180deg)" : "none", transition: "transform 0.2s" }}>
                  ▼
                </span>
              </motion.div>

              {/* Expanded content */}
              {isExpanded && (
                <div style={{ padding: "12px 16px" }}>
                  {/* Default data preview */}
                  {hasDef && (
                    <div style={{ marginBottom: 12 }}>
                      <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", marginBottom: 6 }}>
                        <label style={{ ...labelStyle, marginBottom: 0 }}>Default Data</label>
                        <motion.button whileHover={{ scale: 1.04 }}
                          onClick={(e) => { e.stopPropagation(); toggleOverride(cat.id); }}
                          style={{
                            background: overrideMode === "replace" ? "rgba(255,107,107,0.1)" : overrideMode === "add" ? "rgba(108,99,255,0.1)" : "rgba(0,200,83,0.08)",
                            border: `1px solid ${overrideMode === "replace" ? "#FF6B6B" : overrideMode === "add" ? "#6C63FF" : "#00C853"}`,
                            borderRadius: 6, padding: "3px 8px", fontSize: 10, fontWeight: 600,
                            color: overrideMode === "replace" ? "#FF6B6B" : overrideMode === "add" ? "#6C63FF" : "#00C853",
                            cursor: "pointer",
                          }}>
                          {getOverrideLabel(cat.id)}
                        </motion.button>
                      </div>
                      <div style={{
                        background: "#0a0a14", border: "1px solid #1e1e32", borderRadius: 8,
                        padding: "8px 10px", maxHeight: 150, overflowY: "auto",
                        fontSize: 11, color: "#6b7280", fontFamily: "monospace",
                        whiteSpace: "pre-wrap", lineHeight: 1.5,
                        opacity: overrideMode === "replace" ? 0.3 : 1,
                        textDecoration: overrideMode === "replace" ? "line-through" : "none",
                      }}>
                        {defText.slice(0, 800)}{defText.length > 800 ? "\n..." : ""}
                      </div>
                    </div>
                  )}

                  {/* Drop zone */}
                  <div
                    onDragOver={e => { e.preventDefault(); setDragCat(cat.id); }}
                    onDragLeave={() => setDragCat(null)}
                    onDrop={e => handleFiles(cat.id, e)}
                    onClick={() => { activeCatRef.current = cat.id; fileInputRef.current?.click(); }}
                    style={{
                      border: `2px dashed ${isDragTarget ? "#6C63FF" : "#1e1e32"}`,
                      borderRadius: 10, padding: "20px 14px", textAlign: "center",
                      cursor: "pointer", transition: "all 0.2s",
                      background: isDragTarget ? "rgba(108,99,255,0.06)" : "transparent",
                    }}>
                    <div style={{ fontSize: 12, color: isDragTarget ? "#6C63FF" : "#6b7280", fontWeight: 600 }}>
                      Drop files or click to upload
                    </div>
                    <div style={{ fontSize: 10, color: "#3a3a50", marginTop: 2 }}>
                      {cat.placeholder}
                    </div>
                  </div>

                  {/* File list */}
                  {files.length > 0 && (
                    <div style={{ marginTop: 8 }}>
                      {files.map(f => (
                        <div key={f.id} style={{
                          display: "flex", alignItems: "center", gap: 8, padding: "5px 8px",
                          background: "#0a0a14", borderRadius: 6, marginBottom: 4, fontSize: 12,
                        }}>
                          <span>{getFileIcon(f.name)}</span>
                          <span style={{ flex: 1, color: "#e8e8f0", overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                            {f.name}
                          </span>
                          <span style={{ color: "#3a3a50", fontSize: 10 }}>{(f.size / 1024).toFixed(0)} KB</span>
                          <motion.button whileHover={{ scale: 1.1 }}
                            onClick={() => removeFile(cat.id, f.id)}
                            style={{ background: "none", border: "none", color: "#FF6B6B", cursor: "pointer", fontSize: 12, padding: 2 }}>
                            ✕
                          </motion.button>
                        </div>
                      ))}
                    </div>
                  )}
                </div>
              )}
            </Card>
          );
        })}
      </div>

      <input ref={fileInputRef} type="file" multiple accept=".pdf,.csv,.txt,.json,.md,.xlsx,.docx"
        onChange={e => { if (activeCatRef.current) handleFiles(activeCatRef.current, e); }}
        style={{ display: "none" }} />
    </div>
  );
}
