import React, { useMemo, useState } from "react";

const COLORS = {
  Gene: "#38bdf8",
  Drug: "#10b981",
  GeneticVariant: "#f59e0b",
  BiologicalPathway: "#a855f7",
  SideEffect: "#ef4444",
  Phenotype: "#06b6d4",
};

// A5: Evidence level mapping
const EVIDENCE_LEVELS = {
  "ClinVar": 1,
  "CPIC": 1,
  "PharmGKB": 1,
  "DGIdb": 2,
  "Reactome": 2,
  "OnSIDES": 2,
  "SIDER": 3,
  "default": 3
};

function getEvidenceLevel(source) {
  if (!source) return 3;
  for (const [key, level] of Object.entries(EVIDENCE_LEVELS)) {
    if (source.includes(key)) return level;
  }
  return EVIDENCE_LEVELS.default;
}

export default function GraphViewer({ subgraph, agentPath, patientGenotype }) {
  // A5: Larger canvas, zoom, filters
  const [filterRel, setFilterRel] = useState("ALL");
  const [hideLevel3, setHideLevel3] = useState(true); // A5: Hide level 3 by default
  const [zoom, setZoom] = useState(1.0);
  const [hovered, setHovered] = useState(null);

  const layout = useMemo(() => {
    const nodes = (subgraph?.nodes || []).slice(0, 80); // More nodes for larger canvas
    const W = 1200; // A5: Larger canvas
    const H = 700;
    
    // Mark genes without patient genotype
    const patientGenes = Object.keys(patientGenotype || {});
    
    const byType = {};
    nodes.forEach((n) => {
      // A5: Mark genes with no patient genotype
      if (n.type === "Gene" && !patientGenes.some(pg => n.label.includes(pg) || n.id.includes(pg))) {
        n.missingGenotype = true;
      }
      byType[n.type] = byType[n.type] || [];
      byType[n.type].push(n);
    });
    
    const order = ["Gene", "GeneticVariant", "Drug", "BiologicalPathway", "Phenotype", "SideEffect"];
    const positioned = [];
    
    order.forEach((t, colIdx) => {
      const group = byType[t] || [];
      const x = 100 + (colIdx / Math.max(1, order.length - 1)) * (W - 200);
      group.forEach((n, idx) => {
        const y = 60 + ((idx + 0.5) / Math.max(1, group.length)) * (H - 120);
        positioned.push({ ...n, x, y });
      });
    });
    
    Object.keys(byType).forEach((t) => {
      if (!order.includes(t)) {
        byType[t].forEach((n, idx) => positioned.push({ ...n, x: W / 2, y: 60 + idx * 30 }));
      }
    });
    
    const byId = Object.fromEntries(positioned.map((n) => [n.id, n]));
    
    const edges = (subgraph?.edges || []).map(e => ({
      ...e,
      evidenceLevel: getEvidenceLevel(e.source_db)
    })).filter((e) => byId[e.source] && byId[e.target]);
    
    // A5: Mark agent's path
    const agentEntities = new Set();
    if (agentPath) {
      agentPath.forEach(call => {
        if (call.arguments && call.arguments.entity) {
          agentEntities.add(call.arguments.entity);
        }
        if (call.result && call.result.entities) {
          call.result.entities.forEach(ent => agentEntities.add(ent));
        }
      });
    }
    
    positioned.forEach(n => {
      if (agentEntities.has(n.id) || agentEntities.has(n.label)) {
        n.inAgentPath = true;
      }
    });
    
    const rels = Array.from(new Set(edges.map((e) => e.relation)));
    return { W, H, nodes: positioned, byId, edges, rels };
  }, [subgraph, agentPath, patientGenotype]);

  if (!subgraph?.nodes?.length) {
    return (
      <div style={{ 
        padding: 40, 
        textAlign: "center", 
        color: "#94a3b8", 
        fontSize: 14,
        border: "2px dashed #2a3a5f",
        borderRadius: 10,
        minHeight: 400,
        display: "flex",
        flexDirection: "column",
        justifyContent: "center",
        alignItems: "center"
      }}>
        <svg width="80" height="80" viewBox="0 0 24 24" fill="none" stroke="#94a3b8" strokeWidth="2">
          <circle cx="12" cy="12" r="3"/>
          <circle cx="4" cy="4" r="2"/>
          <circle cx="20" cy="4" r="2"/>
          <circle cx="4" cy="20" r="2"/>
          <circle cx="20" cy="20" r="2"/>
          <line x1="12" y1="9" x2="12" y2="4"/>
          <line x1="12" y1="15" x2="4" y2="20"/>
          <line x1="12" y1="15" x2="20" y2="20"/>
        </svg>
        <p style={{ marginTop: 16, marginBottom: 4 }}>No Knowledge Graph Data</p>
        <p style={{ fontSize: 12, margin: 0 }}>Run an AI Assessment to populate the evidence graph</p>
      </div>
    );
  }

  // A5: Filter by evidence level
  const visibleEdges = layout.edges.filter((e) => {
    if (hideLevel3 && e.evidenceLevel === 3) return false;
    return filterRel === "ALL" || e.relation === filterRel;
  });

  const visibleNodes = layout.nodes.filter(n => {
    // Keep node if it's part of any visible edge
    return visibleEdges.some(e => e.source === n.id || e.target === n.id);
  });

  return (
    <div>
      {/* A5: Controls for zoom, filters, evidence levels */}
      <div style={{ 
        display: "flex", 
        flexWrap: "wrap", 
        gap: 10, 
        alignItems: "center", 
        marginBottom: 12,
        padding: 12,
        background: "#1a2332",
        borderRadius: 8
      }}>
        <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
          {Object.entries(COLORS).map(([k, c]) => (
            <span key={k} className="pill" style={{ borderColor: c, color: c, fontSize: 11 }}>{k}</span>
          ))}
        </div>
        
        <div style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "center", width: "100%" }}>
          {/* A5: Zoom control */}
          <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
            <span style={{ fontSize: 12, color: "#94a3b8" }}>Zoom:</span>
            <button
              className="btn secondary"
              style={{ padding: "4px 8px", fontSize: 12 }}
              onClick={() => setZoom(Math.max(0.5, zoom - 0.1))}
            >
              −
            </button>
            <span style={{ fontSize: 12, minWidth: 40, textAlign: "center" }}>{(zoom * 100).toFixed(0)}%</span>
            <button
              className="btn secondary"
              style={{ padding: "4px 8px", fontSize: 12 }}
              onClick={() => setZoom(Math.min(2.0, zoom + 0.1))}
            >
              +
            </button>
            <button
              className="btn secondary"
              style={{ padding: "4px 8px", fontSize: 12 }}
              onClick={() => setZoom(1.0)}
            >
              Reset
            </button>
          </div>

          {/* A5: Evidence level filter */}
          <label style={{ display: "flex", alignItems: "center", gap: 6, fontSize: 12, color: "#94a3b8", whiteSpace: "nowrap" }}>
            <input
              type="checkbox"
              checked={hideLevel3}
              onChange={(e) => setHideLevel3(e.target.checked)}
              style={{ width: "auto" }}
            />
            Hide Level 3 Evidence (default)
          </label>

          {/* Relationship filter */}
          <select
            value={filterRel}
            onChange={(e) => setFilterRel(e.target.value)}
            style={{ width: "auto", minWidth: 160, maxWidth: "100%", fontSize: 12 }}
          >
            <option value="ALL">All Relations ({layout.edges.length})</option>
            {layout.rels.map((r) => (
              <option key={r} value={r}>{r.replace(/_/g, " ")}</option>
            ))}
          </select>
        </div>
      </div>

      {/* Legend */}
      <div style={{ 
        fontSize: 11, 
        color: "#94a3b8", 
        marginBottom: 8,
        display: "flex",
        gap: 16,
        flexWrap: "wrap"
      }}>
        <span>🔵 Gene with patient data</span>
        <span>🔴 Gene without patient genotype</span>
        <span style={{ color: "#fbbf24" }}>★ Entity in agent's path</span>
        <span>Evidence: 🟢 Level 1 (high) · 🟡 Level 2 (medium) · ⚫ Level 3 (low, hidden)</span>
      </div>

      {/* A5: Responsive canvas with zoom */}
      <div style={{
        overflowX: zoom > 1 ? "auto" : "hidden",
        overflowY: "auto",
        border: "1px solid #2a3a5f",
        borderRadius: 10,
        background: "#09101d",
        maxHeight: 700,
        maxWidth: "100%",
        width: "100%",
      }}>
        <svg
          viewBox={`0 0 ${layout.W} ${layout.H}`}
          preserveAspectRatio="xMidYMid meet"
          style={{
            width: zoom <= 1 ? "100%" : `${Math.round(zoom * 100)}%`,
            maxWidth: zoom <= 1 ? "100%" : "none",
            height: "auto",
            display: "block",
          }}
        >
          {/* Draw edges */}
          {visibleEdges.map((e, i) => {
            const a = layout.byId[e.source];
            const b = layout.byId[e.target];
            const levelColor = e.evidenceLevel === 1 ? "#22c55e" : 
                              e.evidenceLevel === 2 ? "#fbbf24" : "#6b7280";
            return (
              <g key={i}>
                <line
                  x1={a.x}
                  y1={a.y}
                  x2={b.x}
                  y2={b.y}
                  stroke={levelColor}
                  strokeWidth={e.evidenceLevel === 1 ? 2 : 1.2}
                  strokeOpacity={e.evidenceLevel === 1 ? 0.9 : 0.5}
                  markerEnd="url(#arrowhead)"
                />
                {/* Relation label (staggered to avoid overlap; full label on hover) */}
                <title>{e.relation}</title>
                {visibleEdges.length <= 20 && (
                  <text
                    x={(a.x + b.x) / 2}
                    y={(a.y + b.y) / 2 - 5 + ((i % 3) - 1) * 10}
                    fontSize="8.5"
                    fill="#94a3b8"
                    textAnchor="middle"
                    opacity="0.8"
                  >
                    {e.relation.replace(/_/g, " ").slice(0, 18)}
                  </text>
                )}
              </g>
            );
          })}

          {/* Define arrowhead marker */}
          <defs>
            <marker
              id="arrowhead"
              markerWidth="10"
              markerHeight="10"
              refX="8"
              refY="3"
              orient="auto"
              markerUnits="strokeWidth"
            >
              <path d="M0,0 L0,6 L9,3 z" fill="#3b4d78" />
            </marker>
          </defs>

          {/* Draw nodes */}
          {visibleNodes.map((n) => {
            const isGene = n.type === "Gene";
            const color = COLORS[n.type] || "#94a3b8";
            const radius = n.inAgentPath ? 10 : (isGene ? 9 : 6);
            
            return (
              <g 
                key={n.id} 
                onMouseEnter={() => setHovered(n)} 
                onMouseLeave={() => setHovered(null)} 
                style={{ cursor: "pointer" }}
              >
                {/* A5: Highlight agent's path with glow */}
                {n.inAgentPath && (
                  <circle 
                    cx={n.x} 
                    cy={n.y} 
                    r={radius + 4} 
                    fill="none"
                    stroke="#fbbf24"
                    strokeWidth="2"
                    opacity="0.6"
                  />
                )}
                
                {/* A5: Mark genes without patient genotype */}
                {n.missingGenotype && (
                  <circle 
                    cx={n.x} 
                    cy={n.y} 
                    r={radius + 2} 
                    fill="none"
                    stroke="#ef4444"
                    strokeWidth="1.5"
                    strokeDasharray="2,2"
                  />
                )}
                
                <circle 
                  cx={n.x} 
                  cy={n.y} 
                  r={radius} 
                  fill={color}
                  stroke={n.inAgentPath ? "#fbbf24" : "none"}
                  strokeWidth={n.inAgentPath ? 2 : 0}
                />
                
                <text 
                  x={n.x + (radius + 3)} 
                  y={n.y + 4} 
                  fontSize={n.inAgentPath ? "11" : "10"} 
                  fill={n.inAgentPath ? "#fbbf24" : "#e2e8f0"}
                  fontWeight={n.inAgentPath ? "600" : "normal"}
                >
                  {String(n.label).slice(0, 24)}
                </text>
              </g>
            );
          })}
        </svg>
      </div>

      {/* Stats */}
      <div style={{ 
        marginTop: 10, 
        fontSize: 12, 
        color: "#94a3b8",
        display: "flex",
        justifyContent: "space-between",
        flexWrap: "wrap",
        gap: 10
      }}>
        <div>
          Showing {visibleNodes.length}/{layout.nodes.length} nodes · {visibleEdges.length}/{layout.edges.length} edges
        </div>
        {hovered && (
          <div>
            <strong style={{ color: "#e2e8f0" }}>{hovered.label}</strong> 
            <span style={{ color: "#94a3b8" }}> ({hovered.type})</span>
            {hovered.inAgentPath && <span style={{ color: "#fbbf24" }}> ★ Agent Path</span>}
            {hovered.missingGenotype && <span style={{ color: "#ef4444" }}> ⚠️ No Patient Data</span>}
          </div>
        )}
      </div>
    </div>
  );
}
