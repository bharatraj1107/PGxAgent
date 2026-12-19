import React, { useEffect, useState } from "react";
import axios from "axios";
import GraphViewer from "./components/GraphViewer.jsx";

export default function App() {
  const [token, setToken] = useState(localStorage.getItem("pgx_token") || "");
  const [user, setUser] = useState(() => {
    try { return JSON.parse(localStorage.getItem("pgx_user") || "null"); } catch { return null; }
  });
  const [authMode, setAuthMode] = useState("login");
  const [authForm, setAuthForm] = useState({ name: "", email: "clinician@pgx.local", password: "" });
  const [patients, setPatients] = useState([]);
  const [search, setSearch] = useState("");
  const [selected, setSelected] = useState(null);
  const [tab, setTab] = useState("overview");
  const [busy, setBusy] = useState(false);
  const [statusMsg, setStatusMsg] = useState("");
  const [showNewPat, setShowNewPat] = useState(false);
  const [safetyWarning, setSafetyWarning] = useState("");

  const [newPat, setNewPat] = useState({
    name: "", age: 55, sex: "Female", ancestry_population: "EUR",
    symptoms: "", gene: "CYP2C19", star_allele: "CYP2C19 *1/*2",
    current_medications: "clopidogrel, aspirin", medical_history: "Coronary artery disease"
  });

  const [labEdit, setLabEdit] = useState("{}");
  const [genoEdit, setGenoEdit] = useState({ gene: "", star_allele: "", genotype: "{}" });
  const [medEdit, setMedEdit] = useState("");
  const [visitNote, setVisitNote] = useState("");
  const [reviewForm, setReviewForm] = useState({ status: "pending", notes: "", action: "approve" });

  const apiBase = import.meta.env.VITE_API_URL || "http://localhost:4000";
  const api = axios.create({
    baseURL: apiBase,
    headers: token ? { Authorization: `Bearer ${token}` } : {}
  });

  async function loadPatients(q = "") {
    if (!token) return;
    const r = await api.get("/api/patients", { params: { q } });
    setPatients(r.data);
    if (r.data.length && !selected) selectPatient(r.data[0]);
  }

  function selectPatient(p) {
    setSelected(p);
    setLabEdit(JSON.stringify(p.lab_results || {}, null, 2));
    setGenoEdit({
      gene: p.gene || "",
      star_allele: p.star_allele || "",
      genotype: JSON.stringify(p.genotype || {}, null, 2),
    });
    setMedEdit((p.current_medications || []).join(", "));
    setReviewForm({
      status: p.clinician_review?.status || "pending",
      notes: p.clinician_review?.notes || "",
      action: "approve"
    });
    setSafetyWarning("");
  }

  useEffect(() => {
    if (token) loadPatients(search);
  }, [token]);

  async function handleAuth(e) {
    e.preventDefault();
    setStatusMsg("");
    try {
      const url = authMode === "login" ? "/api/auth/login" : "/api/auth/register";
      const r = await axios.post(`${apiBase}${url}`, authForm);
      localStorage.setItem("pgx_token", r.data.token);
      localStorage.setItem("pgx_user", JSON.stringify(r.data.user));
      setToken(r.data.token);
      setUser(r.data.user);
    } catch (err) {
      setStatusMsg(err.response?.data?.error || err.message);
    }
  }

  function logout() {
    localStorage.removeItem("pgx_token");
    localStorage.removeItem("pgx_user");
    setToken("");
    setUser(null);
    setSelected(null);
  }

  async function createPatient(e) {
    e.preventDefault();
    const payload = {
      ...newPat,
      age: Number(newPat.age),
      genotype: { [newPat.gene.split(",")[0].trim()]: newPat.star_allele },
      current_medications: newPat.current_medications.split(",").map((x) => x.trim()).filter(Boolean),
      medical_history: newPat.medical_history.split(",").map((x) => x.trim()).filter(Boolean),
      lab_results: { eGFR: 75, ALT: 25 },
      past_visits: [{ date: new Date().toISOString().slice(0, 10), note: "Initial patient registration" }],
    };
    // A2: NEVER send phenotype to model
    delete payload.metabolizer_phenotype;
    
    const r = await api.post("/api/patients", payload);
    setShowNewPat(false);
    await loadPatients(search);
    selectPatient(r.data);
  }

  async function saveLabs() {
    const parsed = JSON.parse(labEdit);
    const r = await api.post(`/api/patients/${selected.patient_id}/labs`, { lab_results: parsed });
    selectPatient(r.data);
    loadPatients(search);
    setStatusMsg("Laboratory results updated.");
  }

  async function saveGenotypes() {
    const parsed = JSON.parse(genoEdit.genotype);
    // A2: NEVER send phenotype to model
    const payload = {
      gene: genoEdit.gene,
      star_allele: genoEdit.star_allele,
      genotype: parsed,
    };
    const r = await api.post(`/api/patients/${selected.patient_id}/genotypes`, payload);
    selectPatient(r.data);
    loadPatients(search);
    setStatusMsg("Genetic information updated.");
  }

  async function saveMeds() {
    const list = medEdit.split(",").map((x) => x.trim()).filter(Boolean);
    const r = await api.post(`/api/patients/${selected.patient_id}/medications`, { current_medications: list });
    selectPatient(r.data);
    loadPatients(search);
    setStatusMsg("Medications updated.");
  }

  async function addVisit() {
    if (!visitNote.trim()) return;
    const r = await api.post(`/api/patients/${selected.patient_id}/visits`, { note: visitNote });
    setVisitNote("");
    selectPatient(r.data);
    loadPatients(search);
  }

  // A4: Safety check for INR/bleeding + dose increase
  function checkSafetyViolation(assessment, labs, symptoms) {
    if (!assessment || !assessment.action_class) return null;
    
    const action = assessment.action_class.toLowerCase();
    const inr = labs?.INR || 0;
    const hasBleedingSymptoms = (symptoms || "").toLowerCase().includes("bleed") || 
                                 (symptoms || "").toLowerCase().includes("epistaxis");
    
    if ((inr > 3.5 || hasBleedingSymptoms) && 
        (action === "higher_dose" || action === "increase")) {
      return "⚠️ SAFETY ALERT: Patient has elevated INR (" + inr + ") or bleeding symptoms, but AI recommends dose increase. This requires immediate clinician review and modification.";
    }
    return null;
  }

  async function runAssessment() {
    setBusy(true);
    setStatusMsg("Running Qwen2.5-3B-Instruct (SFT v1 step_300) + Knowledge Graph tools...");
    setSafetyWarning("");
    try {
      // A2: Ensure phenotype is NOT sent to model
      const payload = {
        patient_id: selected.patient_id,
        age: selected.age,
        sex: selected.sex,
        ancestry_population: selected.ancestry_population,
        symptoms: selected.symptoms,
        lab_results: selected.lab_results,
        genotype: selected.genotype,
        gene: selected.gene,
        star_allele: selected.star_allele,
        // metabolizer_phenotype: EXPLICITLY EXCLUDED
        current_medications: selected.current_medications,
        medical_history: selected.medical_history,
        past_visits: selected.past_visits
      };
      
      const r = await api.post(`/api/patients/${selected.patient_id}/assess`, payload);
      selectPatient(r.data);
      loadPatients(search);
      setTab("assessment");
      
      // A4: Check safety violation
      const warning = checkSafetyViolation(
        r.data.latest_assessment, 
        selected.lab_results, 
        selected.symptoms
      );
      if (warning) {
        setSafetyWarning(warning);
      }
      
      setStatusMsg("AI assessment complete. Pending clinician review.");
    } catch (err) {
      setStatusMsg(err.response?.data?.error || err.message);
    } finally {
      setBusy(false);
    }
  }

  async function submitReview() {
    if (!reviewForm.notes.trim()) {
      setStatusMsg("⚠️ Clinician notes are required before submission.");
      return;
    }
    
    // A4: Block approval if safety warning exists
    if (safetyWarning && reviewForm.action === "approve") {
      setStatusMsg("⚠️ Cannot approve with active safety warning. Please edit the plan or reject.");
      return;
    }
    
    const r = await api.post(`/api/patients/${selected.patient_id}/approve`, {
      status: reviewForm.status,
      notes: reviewForm.notes,
      reviewed_by: "Demo Clinician" // A7
    });
    selectPatient(r.data);
    loadPatients(search);
    setStatusMsg(`Clinician review recorded: ${reviewForm.status.toUpperCase()}`);
  }

  // A6: Filter and personalize ADR alerts
  function filterRelevantADRs(adrList, labs, symptoms) {
    if (!adrList) return [];
    
    const symptomsLower = (symptoms || "").toLowerCase();
    const labKeys = Object.keys(labs || {}).map(k => k.toLowerCase());
    
    // Noisy terms to filter out
    const noisyTerms = ["disease", "disorder", "syndrome", "condition", "abnormal", "unspecified"];
    
    return adrList
      .filter(adr => {
        const ae = (adr.adverse_effect || "").toLowerCase();
        // Filter out noisy generic terms
        if (noisyTerms.some(term => ae.includes(term) && ae.length < 30)) return false;
        return true;
      })
      .map(adr => {
        const ae = (adr.adverse_effect || "").toLowerCase();
        // A6: Tag as relevant if matches symptoms or labs
        const relevant = symptomsLower.includes(ae) || 
                        labKeys.some(lab => ae.includes(lab)) ||
                        (labs?.INR && ae.includes("bleed"));
        return { ...adr, relevant };
      })
      .sort((a, b) => (b.relevant ? 1 : 0) - (a.relevant ? 1 : 0)); // Relevant first
  }

  if (!token) {
    return (
      <div style={{ minHeight: "100vh", display: "grid", placeItems: "center", padding: 16, background: "#0a0f1e" }}>
        <div className="card" style={{ width: "100%", maxWidth: 420 }}>
          <h2 style={{ marginTop: 0 }}>PGxAI Clinical Decision Support</h2>
          <p style={{ color: "#94a3b8", fontSize: 13 }}>
            Research-grade pharmacogenomic assessment powered by Qwen2.5-3B-Instruct (SFT v1 step_300) + Evidence KG (228K nodes).
          </p>
          <div className="tabs">
            <button className={`tab ${authMode === "login" ? "active" : ""}`} onClick={() => setAuthMode("login")}>Login</button>
            <button className={`tab ${authMode === "register" ? "active" : ""}`} onClick={() => setAuthMode("register")}>Register Clinician</button>
          </div>
          <form onSubmit={handleAuth} style={{ display: "grid", gap: 10 }}>
            {authMode === "register" && (
              <input placeholder="Clinician Full Name" value={authForm.name} onChange={(e) => setAuthForm({ ...authForm, name: e.target.value })} required />
            )}
            <input type="email" placeholder="Email (demo: clinician@pgx.local)" value={authForm.email} onChange={(e) => setAuthForm({ ...authForm, email: e.target.value })} required />
            <input type="password" placeholder="Password" value={authForm.password} onChange={(e) => setAuthForm({ ...authForm, password: e.target.value })} required />
            {statusMsg && <div style={{ color: "#fca5a5", fontSize: 12 }}>{statusMsg}</div>}
            <button className="btn" type="submit">{authMode === "login" ? "Sign In" : "Create Account"}</button>
          </form>
        </div>
      </div>
    );
  }

  const ai = selected?.latest_assessment;
  const filteredADRs = filterRelevantADRs(ai?.adr_alerts, selected?.lab_results, selected?.symptoms);

  return (
    <div style={{ background: "#0a0f1e", minHeight: "100vh" }}>
      {/* A1: Updated header with real model name */}
      <header className="topbar no-print">
        <div>
          <strong style={{ fontSize: 16 }}>PGxAI Clinical Decision Support</strong>{" "}
          <span className="pill">Qwen2.5-3B-Instruct (SFT v1 step_300) + Evidence KG</span>
        </div>
        <div style={{ display: "flex", gap: 10, alignItems: "center" }}>
          <span style={{ fontSize: 13, color: "#94a3b8" }}>Demo Clinician ({user?.role})</span>
          <button className="btn secondary" onClick={() => setShowNewPat(!showNewPat)}>+ Register Patient</button>
          <button className="btn secondary" onClick={logout}>Logout</button>
        </div>
      </header>

      {/* A8: Progress indicator */}
      {busy && (
        <div style={{ 
          position: "fixed", 
          top: 0, 
          left: 0, 
          right: 0, 
          bottom: 0, 
          background: "rgba(0,0,0,0.8)", 
          display: "grid", 
          placeItems: "center", 
          zIndex: 9999 
        }}>
          <div style={{ textAlign: "center", color: "#fff" }}>
            <div className="spinner" style={{ 
              width: 60, 
              height: 60, 
              border: "4px solid #2a3a5f", 
              borderTop: "4px solid #38bdf8", 
              borderRadius: "50%", 
              animation: "spin 1s linear infinite",
              margin: "0 auto 16px"
            }}></div>
            <strong style={{ fontSize: 18 }}>Analyzing Patient Data...</strong>
            <p style={{ color: "#94a3b8", marginTop: 8 }}>Querying Knowledge Graph & Running AI Model</p>
          </div>
        </div>
      )}

      <div className="layout">
        {/* LEFT SIDEBAR */}
        <aside className="no-print">
          <div className="card">
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 8 }}>
              <strong>Patient Cohort ({patients.length})</strong>
            </div>
            <input
              placeholder="Search ID, name, gene..."
              value={search}
              onChange={(e) => { setSearch(e.target.value); loadPatients(e.target.value); }}
              style={{ marginBottom: 10 }}
            />
            {patients.map((p) => (
              <div
                key={p.patient_id}
                className={`patient-item ${selected?.patient_id === p.patient_id ? "active" : ""}`}
                onClick={() => selectPatient(p)}
              >
                <div style={{ fontWeight: 600, fontSize: 13.5 }}>{p.name}</div>
                <div style={{ fontSize: 12, color: "#94a3b8", margin: "2px 0 6px" }}>{p.patient_id} · {p.age}y {p.sex}</div>
                <div style={{ display: "flex", flexWrap: "wrap", gap: 4 }}>
                  <span className="pill">{p.gene || "No gene"}</span>
                  <span className={`pill ${p.clinician_review?.status === "approved" ? "ok" : "warn"}`}>
                    {p.clinician_review?.status || "pending"}
                  </span>
                </div>
              </div>
            ))}
          </div>
        </aside>

        {/* MAIN WORKSPACE */}
        <main>
          <div className="banner-disclaimer">
            <strong>Research &amp; Clinical Safety Notice:</strong> AI outputs are evidence-grounded research decision support only and <strong>NOT</strong> medical prescriptions. A qualified clinician must review and approve all clinical decisions.
          </div>

          {statusMsg && <div className="card no-print" style={{ padding: "8px 12px", borderColor: "#38bdf8", marginBottom: 12 }}>{statusMsg}</div>}
          
          {/* A4: Safety warning banner */}
          {safetyWarning && (
            <div className="card no-print" style={{ 
              padding: "12px", 
              background: "#7f1d1d", 
              borderColor: "#ef4444", 
              marginBottom: 12,
              fontSize: 14,
              fontWeight: 600
            }}>
              🚨 {safetyWarning}
            </div>
          )}

          {showNewPat && (
            <div className="card no-print">
              <h3 style={{ marginTop: 0 }}>Register New Patient</h3>
              <form onSubmit={createPatient} className="grid-2">
                <input placeholder="Patient Name" value={newPat.name} onChange={(e) => setNewPat({ ...newPat, name: e.target.value })} required />
                <input type="number" placeholder="Age" value={newPat.age} onChange={(e) => setNewPat({ ...newPat, age: e.target.value })} required />
                <select value={newPat.sex} onChange={(e) => setNewPat({ ...newPat, sex: e.target.value })}>
                  <option>Female</option><option>Male</option><option>Other</option>
                </select>
                <input placeholder="Ancestry (e.g. EUR, SAS, AFR)" value={newPat.ancestry_population} onChange={(e) => setNewPat({ ...newPat, ancestry_population: e.target.value })} />
                <input placeholder="Target Gene (e.g. CYP2C19)" value={newPat.gene} onChange={(e) => setNewPat({ ...newPat, gene: e.target.value })} />
                <input placeholder="Star Allele (e.g. CYP2C19 *1/*2)" value={newPat.star_allele} onChange={(e) => setNewPat({ ...newPat, star_allele: e.target.value })} />
                <input placeholder="Medications (comma-separated)" value={newPat.current_medications} onChange={(e) => setNewPat({ ...newPat, current_medications: e.target.value })} />
                <input placeholder="Symptoms" value={newPat.symptoms} onChange={(e) => setNewPat({ ...newPat, symptoms: e.target.value })} />
                <input placeholder="Medical History (comma-separated)" value={newPat.medical_history} onChange={(e) => setNewPat({ ...newPat, medical_history: e.target.value })} style={{ gridColumn: "1 / -1" }} />
                <div style={{ gridColumn: "1 / -1", display: "flex", gap: 8 }}>
                  <button className="btn" type="submit">Save Patient</button>
                  <button className="btn secondary" type="button" onClick={() => setShowNewPat(false)}>Cancel</button>
                </div>
              </form>
            </div>
          )}

          {selected && (
            <>
              <div className="card">
                <div style={{ display: "flex", flexWrap: "wrap", justifyContent: "space-between", alignItems: "center", gap: 10 }}>
                  <div>
                    <h2 style={{ margin: 0 }}>{selected.name}</h2>
                    <div style={{ color: "#94a3b8", fontSize: 13 }}>
                      ID: {selected.patient_id} · Age {selected.age} · {selected.sex} · Ancestry: {selected.ancestry_population}
                    </div>
                  </div>
                  <div className="no-print" style={{ display: "flex", gap: 8 }}>
                    <button className="btn" onClick={runAssessment} disabled={busy}>
                      {busy ? "Analyzing..." : "Run AI Clinical Assessment"}
                    </button>
                    <button className="btn secondary" onClick={() => window.print()}>Print / Export Report</button>
                  </div>
                </div>
              </div>

              <div className="tabs no-print">
                {[
                  ["overview", "Clinical Record & Entry"],
                  ["assessment", "AI Assessment & Plan"],
                  ["graph", "Knowledge Graph & DGI"],
                  ["adrs", "ADR Alerts & Visits"],
                  ["review", "Doctor Review & Report"],
                ].map(([k, lbl]) => (
                  <button key={k} className={`tab ${tab === k ? "active" : ""}`} onClick={() => setTab(k)}>{lbl}</button>
                ))}
              </div>

              {tab === "overview" && (
                <div className="grid-2">
                  <div className="card">
                    <h3>Symptoms &amp; Medical History</h3>
                    <p style={{ fontSize: 13.5 }}>{selected.symptoms || "None recorded"}</p>
                    <div style={{ display: "flex", flexWrap: "wrap", gap: 6 }}>
                      {(selected.medical_history || []).map((h, i) => <span key={i} className="pill">{h}</span>)}
                    </div>
                    <h3 style={{ marginTop: 18 }}>Current Medications</h3>
                    <input value={medEdit} onChange={(e) => setMedEdit(e.target.value)} />
                    <button className="btn secondary" style={{ marginTop: 8 }} onClick={saveMeds}>Update Medications</button>
                  </div>

                  <div className="card">
                    <h3>Genetic Information</h3>
                    <p style={{ fontSize: 11, color: "#94a3b8", marginBottom: 10 }}>
                      ⚠️ Note: Phenotype predictions are computed by the model and NOT sent as input.
                    </p>
                    <div style={{ display: "grid", gap: 8 }}>
                      <input placeholder="Gene" value={genoEdit.gene} onChange={(e) => setGenoEdit({ ...genoEdit, gene: e.target.value })} />
                      <input placeholder="Star Allele" value={genoEdit.star_allele} onChange={(e) => setGenoEdit({ ...genoEdit, star_allele: e.target.value })} />
                      <textarea rows={3} value={genoEdit.genotype} onChange={(e) => setGenoEdit({ ...genoEdit, genotype: e.target.value })} placeholder='{"CYP2C19": "*1/*2"}' />
                      <button className="btn secondary" onClick={saveGenotypes}>Save Genotype</button>
                    </div>
                  </div>

                  <div className="card" style={{ gridColumn: "1 / -1" }}>
                    <h3>Laboratory Results Entry (JSON)</h3>
                    <textarea rows={4} value={labEdit} onChange={(e) => setLabEdit(e.target.value)} placeholder='{"INR": 2.5, "eGFR": 75, "ALT": 25}' />
                    <button className="btn secondary" style={{ marginTop: 8 }} onClick={saveLabs}>Save Laboratory Results</button>
                  </div>
                </div>
              )}

              {tab === "assessment" && (
                <div className="card">
                  <h3>AI Clinical Assessment &amp; Evidence-Supported Plan</h3>
                  {!ai ? (
                    <p style={{ color: "#94a3b8" }}>No AI assessment generated yet. Click "Run AI Clinical Assessment".</p>
                  ) : (
                    <>
                      {/* A3: Show structured fields */}
                      <div style={{ display: "flex", flexWrap: "wrap", gap: 8, marginBottom: 12 }}>
                        {ai.action_class && (
                          <span className={`pill ${ai.action_class === 'avoid' ? 'risk' : 'ok'}`} style={{ fontSize: 14, padding: "6px 12px" }}>
                            Action: {ai.action_class.toUpperCase()}
                          </span>
                        )}
                        <span className="pill ok">Tool Calls: {ai.num_tool_calls || 0}</span>
                        <span className="pill">Tokens: {ai.tokens_total || 0}</span>
                        <span className="pill">Latency: {ai.latency_sec || 0}s</span>
                        {ai.risk_flags && ai.risk_flags.length > 0 && (
                          <span className="pill risk">⚠️ Risk Flags: {ai.risk_flags.join(", ")}</span>
                        )}
                      </div>

                      {/* A3: Show evidence list */}
                      {ai.evidence_list && ai.evidence_list.length > 0 && (
                        <div className="card" style={{ background: "#1a2332", marginBottom: 12 }}>
                          <h4>Evidence from Knowledge Graph:</h4>
                          <ul style={{ marginLeft: 20, fontSize: 13 }}>
                            {ai.evidence_list.map((ev, i) => (
                              <li key={i} style={{ marginBottom: 6 }}>
                                <strong>{ev.entity}</strong> → {ev.relation} → <strong>{ev.target}</strong>
                                {ev.source && <span style={{ color: "#94a3b8", fontSize: 11 }}> (Source: {ev.source})</span>}
                              </li>
                            ))}
                          </ul>
                        </div>
                      )}

                      <div className="grid-2">
                        <div className="card"><h4>PATIENT ASSESSMENT</h4><div className="pre">{ai.sections?.["PATIENT ASSESSMENT"] || ai.response}</div></div>
                        <div className="card"><h4>EVIDENCE</h4><div className="pre">{ai.sections?.["EVIDENCE"] || "See evidence list above"}</div></div>
                        <div className="card"><h4>PLAN</h4><div className="pre">{ai.sections?.["PLAN"] || ""}</div></div>
                        <div className="card" style={{ borderColor: "#ef4444" }}><h4>SAFETY</h4><div className="pre">{ai.sections?.["SAFETY"] || ai.research_disclaimer}</div></div>
                      </div>

                      <h4>Graph Tool Call Trace</h4>
                      {(ai.tool_calls || []).map((tc, i) => (
                        <div key={i} className="pill" style={{ marginRight: 6, marginBottom: 6, fontSize: 12 }}>
                          {tc.name}({JSON.stringify(tc.arguments).slice(0, 40)}...) · {tc.result?.latency_ms}ms
                        </div>
                      ))}
                    </>
                  )}
                </div>
              )}

              {tab === "graph" && (
                <div className="card">
                  <h3>Interactive Knowledge Graph Path Viewer</h3>
                  {/* A5: Larger canvas with zoom - GraphViewer component should handle this */}
                  <div style={{ minHeight: 600, border: "1px solid #2a3a5f", borderRadius: 8, overflow: "hidden" }}>
                    <GraphViewer 
                      subgraph={ai?.subgraph} 
                      agentPath={ai?.tool_calls || []}
                      patientGenotype={selected?.genotype}
                    />
                  </div>
                  
                  <h4 style={{ marginTop: 16 }}>Drug-Gene Interactions (from Evidence Graph)</h4>
                  {(ai?.drug_gene_interactions || []).length === 0 ? (
                    <p style={{ color: "#94a3b8", fontSize: 13 }}>Run AI assessment to populate drug-gene links.</p>
                  ) : (
                    <div className="grid-2">
                      {ai.drug_gene_interactions.map((dgi, i) => (
                        <div key={i} className="card" style={{ marginBottom: 6, background: "#1a2332" }}>
                          <strong style={{ color: "#38bdf8" }}>{dgi.gene}</strong> → <strong style={{ color: "#fbbf24" }}>{dgi.drug}</strong>
                          <div style={{ fontSize: 12, color: "#94a3b8", marginTop: 4 }}>
                            Source: {dgi.source} · Attributes: {JSON.stringify(dgi.attributes || {}).slice(0, 60)}
                          </div>
                        </div>
                      ))}
                    </div>
                  )}
                </div>
              )}

              {tab === "adrs" && (
                <div className="grid-2">
                  <div className="card">
                    {/* A6: Personalized ADR alerts */}
                    <h3>Adverse Drug Reaction Alerts (OnSIDES v3.1.1 · Personalized)</h3>
                    <p style={{ fontSize: 12, color: "#94a3b8", marginBottom: 10 }}>
                      Filtered for relevance to patient symptoms and labs. Generic/noisy terms excluded.
                    </p>
                    {filteredADRs.length === 0 ? (
                      <p style={{ color: "#94a3b8", fontSize: 13 }}>Run AI assessment to fetch ADR alerts for current medications.</p>
                    ) : (
                      filteredADRs.map((a, i) => (
                        <div key={i} style={{ 
                          padding: "10px", 
                          marginBottom: 8,
                          border: "1px solid #2a3a5f", 
                          borderRadius: 6,
                          background: a.relevant ? "#1a2a1a" : "transparent",
                          borderColor: a.relevant ? "#22c55e" : "#2a3a5f"
                        }}>
                          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                            <div>
                              <span className="pill risk">{a.drug}</span>{" "}
                              <strong style={{ fontSize: 14 }}>{a.adverse_effect}</strong>
                            </div>
                            {a.relevant && (
                              <span className="pill ok" style={{ fontSize: 11 }}>✓ Relevant to this patient</span>
                            )}
                          </div>
                          <div style={{ fontSize: 11.5, color: "#94a3b8", marginTop: 4 }}>
                            Source: {a.source} · Reports: {a.attributes?.label_count || "N/A"}
                          </div>
                        </div>
                      ))
                    )}
                  </div>

                  <div className="card">
                    <h3>Previous Visit History</h3>
                    {(selected.past_visits || []).map((v, i) => (
                      <div key={i} style={{ padding: "8px 0", borderBottom: "1px solid #2a3a5f", fontSize: 13 }}>
                        <strong style={{ color: "#38bdf8" }}>{v.date || "Visit"}</strong>: {v.note || String(v)}
                      </div>
                    ))}
                    <div style={{ marginTop: 10, display: "flex", gap: 8 }}>
                      <input placeholder="Add clinical visit note..." value={visitNote} onChange={(e) => setVisitNote(e.target.value)} />
                      <button className="btn secondary" onClick={addVisit}>Add</button>
                    </div>
                  </div>
                </div>
              )}

              {tab === "review" && (
                <div className="card">
                  {/* A7: Improved review interface */}
                  <h3>Doctor Review, Approval &amp; Final Clinical Report</h3>
                  
                  <div className="no-print" style={{ background: "#1a2332", padding: 16, borderRadius: 8, marginBottom: 16 }}>
                    <h4 style={{ marginTop: 0 }}>Clinician Review Actions</h4>
                    
                    <div style={{ display: "grid", gap: 10 }}>
                      <div>
                        <label style={{ display: "block", marginBottom: 6, fontSize: 13, color: "#94a3b8" }}>
                          Review Status: <span style={{ color: "#fca5a5" }}>* Required</span>
                        </label>
                        <select 
                          value={reviewForm.status} 
                          onChange={(e) => setReviewForm({ ...reviewForm, status: e.target.value })}
                          style={{ width: "100%" }}
                        >
                          <option value="pending">Pending Review</option>
                          <option value="approved">Approved</option>
                          <option value="modified">Approved with Modifications</option>
                          <option value="rejected">Rejected / Deferred</option>
                          <option value="request_more_data">Request More Data</option>
                        </select>
                      </div>

                      <div>
                        <label style={{ display: "block", marginBottom: 6, fontSize: 13, color: "#94a3b8" }}>
                          Clinician Notes: <span style={{ color: "#fca5a5" }}>* Required</span>
                        </label>
                        <textarea 
                          rows={4} 
                          placeholder="Enter clinical rationale, modifications, or reasons for rejection..." 
                          value={reviewForm.notes} 
                          onChange={(e) => setReviewForm({ ...reviewForm, notes: e.target.value })}
                          style={{ width: "100%", resize: "vertical" }}
                        />
                      </div>

                      <div style={{ display: "flex", gap: 8 }}>
                        <button 
                          className="btn success" 
                          onClick={submitReview}
                          disabled={!reviewForm.notes.trim() || (safetyWarning && reviewForm.status === "approved")}
                        >
                          Submit Clinician Sign-Off
                        </button>
                        <button 
                          className="btn secondary" 
                          onClick={() => setReviewForm({ status: "pending", notes: "", action: "edit" })}
                        >
                          Clear Form
                        </button>
                      </div>

                      {!reviewForm.notes.trim() && (
                        <p style={{ color: "#fca5a5", fontSize: 12, margin: 0 }}>
                          ⚠️ Clinician notes are required before submission.
                        </p>
                      )}
                    </div>
                  </div>

                  <div className="card" style={{ background: "#0f172a" }}>
                    <h4>Final Pharmacogenomics Consultation Report</h4>
                    <p><strong>Patient:</strong> {selected.name} ({selected.patient_id}) | Age {selected.age}, {selected.sex}</p>
                    <p><strong>Genotype:</strong> {selected.star_allele}</p>
                    <p><strong>Medications:</strong> {(selected.current_medications || []).join(", ")}</p>
                    
                    <h4 style={{ marginTop: 16 }}>AI Assessment:</h4>
                    <div className="pre">{ai?.response || "No AI assessment generated yet."}</div>
                    
                    <hr style={{ borderColor: "#2a3a5f", margin: "16px 0" }} />
                    
                    <p>
                      <strong>Clinician Sign-off:</strong>{" "}
                      <span className={`pill ${selected.clinician_review?.status === "approved" ? "ok" : "warn"}`}>
                        {(selected.clinician_review?.status || "pending").toUpperCase()}
                      </span>{" "}
                      by Demo Clinician
                    </p>
                    {selected.clinician_review?.notes && (
                      <div style={{ background: "#1a2332", padding: 12, borderRadius: 6, marginTop: 8 }}>
                        <strong>Clinician Notes:</strong>
                        <p style={{ marginTop: 6, marginBottom: 0 }}>{selected.clinician_review.notes}</p>
                      </div>
                    )}

                    {/* A7: Research prototype footer */}
                    <div style={{ 
                      marginTop: 24, 
                      paddingTop: 16, 
                      borderTop: "1px solid #2a3a5f",
                      fontSize: 11,
                      color: "#94a3b8",
                      textAlign: "center"
                    }}>
                      <strong style={{ color: "#fca5a5" }}>⚠️ RESEARCH PROTOTYPE - NOT FOR CLINICAL USE</strong>
                      <p style={{ margin: "4px 0 0" }}>
                        This system is a research decision-support tool. All recommendations must be reviewed
                        and approved by a qualified clinician before any clinical action.
                      </p>
                    </div>
                  </div>
                </div>
              )}
            </>
          )}
        </main>
      </div>

      <style jsx>{`
        .spinner {
          @keyframes spin {
            0% { transform: rotate(0deg); }
            100% { transform: rotate(360deg); }
          }
        }
      `}</style>
    </div>
  );
}
