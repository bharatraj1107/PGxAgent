import React, { useEffect, useRef, useState } from "react";
import axios from "axios";
import GraphViewer from "./components/GraphViewer.jsx";
import assessmentSchema from "../../shared/assessment.schema.json";
import { filterRelevantADRs } from "./adrRelevance.js";

const actionLabels = new Set(assessmentSchema.properties.action.enum);

function extractErrorMessage(err, fallback = "Request failed") {
  if (!err) return fallback;
  const serverErr = err?.response?.data?.error || err?.response?.data?.detail;
  if (typeof serverErr === "string" && serverErr.trim()) return serverErr;
  if (typeof err?.message === "string" && err.message.trim()) return err.message;
  return fallback;
}

function formatToolArgs(args) {
  try {
    if (args === undefined || args === null) return "{}";
    const s = JSON.stringify(args);
    return typeof s === "string" ? s : "{}";
  } catch {
    return "{}";
  }
}

function formatModelNarrative(text) {
  const raw = String(text || "").trim();
  if (!raw) return "";
  const cleaned = raw.replace(/```json[\s\S]*?```/gi, "").trim();
  return cleaned || raw;
}

const canSignOff = (role) => role === "clinician" || role === "admin";
const isPublicDemoHost = () => {
  if (typeof window === "undefined") return false;
  const h = window.location.hostname || "";
  return h !== "127.0.0.1" && h !== "localhost" && h !== "::1";
};

export default function AuditFixedApp() {
  const [token, setToken] = useState(() => {
    const saved = sessionStorage.getItem("pgx_token_v2") || "";
    return saved && saved !== "undefined" && saved !== "null" ? saved : "";
  });
  const [user, setUser] = useState(() => {
    try { return JSON.parse(sessionStorage.getItem("pgx_user_v2") || "null"); } catch { return null; }
  });
  const [authMode, setAuthMode] = useState("login");
  const [authForm, setAuthForm] = useState({ name: "", phone: "", email: "", password: "", role: "researcher", email_otp: "", admin_otp: "" });
  const [otpSentMsg, setOtpSentMsg] = useState("");
  const [patients, setPatients] = useState([]);
  const [search, setSearch] = useState("");
  const [selected, setSelected] = useState(null);
  const [tab, setTab] = useState("overview");
  const [busy, setBusy] = useState(false);
  const [statusMsg, setStatusMsg] = useState("");
  const [errorMsg, setErrorMsg] = useState("");
  const [labErrorMsg, setLabErrorMsg] = useState("");
  const [reviewStatusUnknown, setReviewStatusUnknown] = useState(false);
  const searchTimerRef = useRef(null);
  const [showNewPat, setShowNewPat] = useState(false);
  const [loadedModel, setLoadedModel] = useState(null);
  const [modelMode, setModelMode] = useState("unknown");
  const [reviewerEmail, setReviewerEmail] = useState("");

  const emptyNewPat = {
    name: "", age: "", sex: "Unknown", ancestry_population: "",
    symptoms: "", gene: "", star_allele: "",
    current_medications: "", medical_history: ""
  };
  const [newPat, setNewPat] = useState(emptyNewPat);

  const [labEdit, setLabEdit] = useState("{}");
  const [genoEdit, setGenoEdit] = useState({ gene: "", star_allele: "", genotype: "{}" });
  const [medEdit, setMedEdit] = useState("");
  const [visitNote, setVisitNote] = useState("");
  const [reviewForm, setReviewForm] = useState({ status: "pending", notes: "", override: false, override_reason: "" });

  const apiBase = (import.meta.env.VITE_API_URL || "").replace(/\/+$/, "");
  const api = axios.create({
    baseURL: apiBase,
    headers: token ? { Authorization: `Bearer ${token}` } : {}
  });

  async function loadPatients(q = "") {
    if (!token) return;
    const r = await api.get("/api/patients", { params: { q } });
    const list = Array.isArray(r.data) ? r.data : [];
    setPatients(list);
    if (list.length && !selected) await selectPatient(list[0]);
  }

  function applyPatientToState(p) {
    setSelected(p);
    setLabEdit(JSON.stringify(p?.lab_results || {}, null, 2));
    setGenoEdit({
      gene: p?.gene || "",
      star_allele: p?.star_allele || "",
      genotype: JSON.stringify(p?.genotype || {}, null, 2),
    });
    setMedEdit((Array.isArray(p?.current_medications) ? p.current_medications : []).join(", "));
    setReviewForm({
      status: p?.clinician_review?.status || "pending",
      notes: p?.clinician_review?.notes || "",
      override: Boolean(p?.clinician_review?.override),
      override_reason: p?.clinician_review?.override_reason || ""
    });
    setReviewerEmail("");
    setReviewStatusUnknown(false);
  }

  async function selectPatient(p) {
    applyPatientToState(p);
    if (!p?.patient_id || !token) return;
    const needsDetail = p.lab_results === undefined ||
      (p.latest_assessment && p.latest_assessment.tool_calls === undefined);
    if (needsDetail) {
      try {
        const detail = await api.get(`/api/patients/${p.patient_id}`);
        if (detail?.data) applyPatientToState(detail.data);
      } catch (err) {
        setErrorMsg(extractErrorMessage(err, "Unable to load full patient record."));
      }
    }
  }

  useEffect(() => {
    if (token) {
      loadPatients(search).catch((err) => {
        if (err?.response?.status === 401) {
          logout();
          setStatusMsg("Your session expired. Please sign in again.");
        } else {
          setStatusMsg("Patient list unavailable. Sign in again if your session expired.");
        }
      });
      api.get("/api/health").then(r => {
        setLoadedModel(r.data.ai_service?.model ?? null);
        setModelMode(r.data.ai_service?.model_mode || (r.data.ai_service?.model ? "hybrid_with_llm" : "rules_and_warfarin_only"));
      }).catch(() => {
        setLoadedModel(null);
        setModelMode("unavailable");
      });
    }
    return () => {
      if (searchTimerRef.current) clearTimeout(searchTimerRef.current);
    };
  }, [token]);

  function handleSearchChange(value) {
    setSearch(value);
    if (searchTimerRef.current) clearTimeout(searchTimerRef.current);
    searchTimerRef.current = setTimeout(() => {
      loadPatients(value).catch((err) => setErrorMsg(extractErrorMessage(err, "Search failed.")));
    }, 250);
  }

  async function handleRequestOtp() {
    setStatusMsg("");
    setOtpSentMsg("");
    try {
      const r = await axios.post(`${apiBase}/api/auth/request-otp`, {
        name: authForm.name,
        email: authForm.email,
        role: authForm.role,
        purpose: authForm.role === "researcher" ? "email_verify" : "both",
      });
      setOtpSentMsg(r.data.message || "OTP sent.");
    } catch (err) {
      setStatusMsg(extractErrorMessage(err, "Could not send OTP"));
    }
  }

  async function handleAuth(e) {
    e.preventDefault();
    setStatusMsg("");
    setErrorMsg("");
    try {
      const url = authMode === "login" ? "/api/auth/login" : "/api/auth/register";
      const { name, phone, email, password, role, email_otp, admin_otp } = authForm;
      const body = authMode === "login"
        ? { email, password }
        : (role === "researcher"
          ? { name, phone, email, password, role, email_otp }
          : { name, phone, email, password, role, email_otp, admin_otp });
      const r = await axios.post(`${apiBase}${url}`, body);
      if (!r?.data || typeof r.data.token !== "string" || !r.data.token.trim() || !r.data.user) {
        setStatusMsg(r?.data?.error || "Authentication failed. Please check your OTP and try again.");
        return;
      }
      setStatusMsg("");
      setOtpSentMsg("");
      sessionStorage.setItem("pgx_token_v2", r.data.token);
      sessionStorage.setItem("pgx_user_v2", JSON.stringify(r.data.user));
      setToken(r.data.token);
      setUser(r.data.user);
    } catch (err) {
      setStatusMsg(extractErrorMessage(err, "Authentication failed"));
    }
  }

  function logout() {
    if (token) {
      api.post("/api/auth/logout", {}).catch(() => {});
    }
    sessionStorage.removeItem("pgx_token_v2");
    sessionStorage.removeItem("pgx_user_v2");
    if (searchTimerRef.current) clearTimeout(searchTimerRef.current);
    setToken("");
    setUser(null);
    setPatients([]);
    setSearch("");
    setSelected(null);
    setLoadedModel(null);
    setStatusMsg("");
    setErrorMsg("");
    setLabErrorMsg("");
    setShowNewPat(false);
    setReviewStatusUnknown(false);
    setTab("overview");
    setAuthMode("login");
    setAuthForm({ name: "", phone: "", email: "", password: "", role: "researcher", email_otp: "", admin_otp: "" });
    setOtpSentMsg("");
  }

  async function createPatient(e) {
    e.preventDefault();
    setErrorMsg("");
    try {
      const primaryGene = newPat.gene.split(",")[0].trim();
      const genotype = primaryGene && newPat.star_allele.trim()
        ? { [primaryGene]: newPat.star_allele.trim() }
        : {};
      const payload = {
        ...newPat,
        name: newPat.name.trim(),
        age: Number(newPat.age),
        ancestry_population: newPat.ancestry_population.trim() || "Unknown",
        gene: newPat.gene.trim(),
        star_allele: newPat.star_allele.trim(),
        symptoms: newPat.symptoms.trim(),
        genotype,
        current_medications: newPat.current_medications.split(",").map((x) => x.trim()).filter(Boolean),
        medical_history: newPat.medical_history.split(",").map((x) => x.trim()).filter(Boolean),
        lab_results: {},
        past_visits: [{ date: new Date().toISOString().slice(0, 10), note: "Initial patient registration" }],
      };
      delete payload.metabolizer_phenotype;

      const r = await api.post("/api/patients", payload);
      setNewPat(emptyNewPat);
      setShowNewPat(false);
      await loadPatients(search);
      applyPatientToState(r.data);
      setStatusMsg("Patient created.");
    } catch (err) {
      setErrorMsg(extractErrorMessage(err, "Failed to register patient."));
    }
  }

  async function saveLabs() {
    setErrorMsg("");
    setLabErrorMsg("");
    let parsed;
    try {
      parsed = JSON.parse(labEdit);
    } catch (err) {
      const msg = `Invalid laboratory JSON: ${err.message}`;
      setLabErrorMsg(msg);
      setErrorMsg(msg);
      return;
    }
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
      const msg = "Laboratory results must be a JSON object, e.g. {\"INR\": 2.5}.";
      setLabErrorMsg(msg);
      setErrorMsg(msg);
      return;
    }
    try {
      const r = await api.post(`/api/patients/${selected.patient_id}/labs`, { lab_results: parsed });
      applyPatientToState(r.data);
      await loadPatients(search);
      setStatusMsg("Laboratory results updated.");
    } catch (err) {
      const msg = extractErrorMessage(err, "Failed to save laboratory results.");
      setLabErrorMsg(msg);
      setErrorMsg(msg);
    }
  }

  async function saveGenotypes() {
    setErrorMsg("");
    let parsed;
    try {
      parsed = JSON.parse(genoEdit.genotype);
    } catch (err) {
      setErrorMsg(`Invalid genotype JSON: ${err.message}`);
      return;
    }
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
      setErrorMsg("Genotype map must be a JSON object, e.g. {\"CYP2C19\": \"*1/*2\"}.");
      return;
    }
    try {
      const payload = {
        gene: genoEdit.gene,
        star_allele: genoEdit.star_allele,
        genotype: parsed,
      };
      const r = await api.post(`/api/patients/${selected.patient_id}/genotypes`, payload);
      applyPatientToState(r.data);
      await loadPatients(search);
      setStatusMsg("Genetic information updated.");
    } catch (err) {
      setErrorMsg(extractErrorMessage(err, "Failed to save genetic information."));
    }
  }

  async function saveMeds() {
    setErrorMsg("");
    try {
      const list = medEdit.split(",").map((x) => x.trim()).filter(Boolean);
      const r = await api.post(`/api/patients/${selected.patient_id}/medications`, { current_medications: list });
      applyPatientToState(r.data);
      await loadPatients(search);
      setStatusMsg("Medications updated.");
    } catch (err) {
      setErrorMsg(extractErrorMessage(err, "Failed to update medications."));
    }
  }

  async function addVisit() {
    if (!visitNote.trim()) return;
    setErrorMsg("");
    try {
      const r = await api.post(`/api/patients/${selected.patient_id}/visits`, { note: visitNote });
      setVisitNote("");
      applyPatientToState(r.data);
      await loadPatients(search);
      setStatusMsg("Visit note added.");
    } catch (err) {
      setErrorMsg(extractErrorMessage(err, "Failed to save visit note."));
    }
  }

  async function runAssessment() {
    setBusy(true);
    setErrorMsg("");
    setStatusMsg("Running the configured research assessment...");
    try {
      const r = await api.post(`/api/patients/${selected.patient_id}/assess`, {});
      applyPatientToState(r.data);
      setLoadedModel(r.data.latest_assessment?.model ?? null);
      await loadPatients(search);
      setTab("assessment");
      setStatusMsg("AI assessment complete. Pending clinician review.");
    } catch (err) {
      const msg = extractErrorMessage(err, "AI assessment failed.");
      setStatusMsg(msg);
      setErrorMsg(msg);
    } finally {
      setBusy(false);
    }
  }

  async function submitReview() {
    setErrorMsg("");
    if (!reviewForm.notes.trim()) {
      setStatusMsg("⚠️ Clinician notes are required before submission.");
      return;
    }

    if (safetyWarning && reviewForm.status !== "rejected" && (!reviewForm.override || reviewForm.override_reason.trim().length < 5)) {
      setStatusMsg("Blocked assessments require rejection, or clinician override with a documented reason (min 5 characters).");
      return;
    }
    try {
      const payload = {
        status: reviewForm.status,
        notes: reviewForm.notes,
        assessment_version: selected.latest_assessment?.version,
        ...(reviewForm.override ? { override: true, override_reason: reviewForm.override_reason.trim() } : {})
      };
      const r = await api.post(`/api/patients/${selected.patient_id}/approve`, payload);
      applyPatientToState(r.data);
      await loadPatients(search);
      setStatusMsg(`Clinician review recorded: ${reviewForm.status.toUpperCase()}`);
    } catch (err) {
      const msg = extractErrorMessage(err, "Failed to submit clinician review.");
      setStatusMsg(msg);
      setErrorMsg(msg);
      // G2: Refetch persisted status after a failed sign-off instead of assuming "pending"
      try {
        const refreshed = await api.get(`/api/patients/${selected.patient_id}`);
        if (refreshed?.data) {
          applyPatientToState(refreshed.data);
          setReviewStatusUnknown(false);
        } else {
          setReviewStatusUnknown(true);
        }
      } catch {
        setReviewStatusUnknown(true);
      }
    }
  }

  async function sharePatient() {
    setErrorMsg("");
    try {
      await api.post(`/api/patients/${selected.patient_id}/share`, { email: reviewerEmail.trim() });
      setReviewerEmail("");
      setStatusMsg("Patient access granted to the clinician.");
    } catch (err) {
      const msg = extractErrorMessage(err, "Failed to share patient.");
      setStatusMsg(msg);
      setErrorMsg(msg);
    }
  }

  if (!token) {
    return (
      <div style={{ minHeight: "100vh", display: "grid", placeItems: "center", padding: 16, background: "#0a0f1e" }}>
        <div className="card" style={{ width: "100%", maxWidth: 420 }}>
          <div className="banner-disclaimer" role="note">
            <strong>Research &amp; Clinical Safety Notice:</strong> RESEARCH PROTOTYPE - NOT FOR CLINICAL USE. AI outputs are evidence-grounded research decision support only and <strong>NOT</strong> medical prescriptions. A qualified clinician must review and approve all clinical decisions.
            {isPublicDemoHost() && <div style={{ marginTop: 4 }}><strong>Research demo - enter no real patient data.</strong></div>}
          </div>
          <div style={{ display: "flex", alignItems: "center", gap: 10, marginBottom: 6 }}>
            <div style={{ width: 34, height: 34, borderRadius: 10, background: "linear-gradient(135deg,#0ea5e9,#14b8a6)", display: "grid", placeItems: "center", fontWeight: 800, color: "#020617", fontSize: 15 }}>PGx</div>
            <div>
              <h2 style={{ margin: 0, fontSize: 20, letterSpacing: "-0.02em" }}>PGxAgent</h2>
              <div style={{ fontSize: 11.5, color: "#94a3b8" }}>Pharmacogenomics Clinical Decision Support</div>
            </div>
          </div>

          <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 6, background: "#020617", padding: 4, borderRadius: 10, border: "1px solid #1e293b", margin: "14px 0 16px" }}>
            <button
              type="button"
              onClick={() => { setAuthMode("login"); setStatusMsg(""); setOtpSentMsg(""); }}
              style={{
                padding: "9px 12px", borderRadius: 7, border: "none", cursor: "pointer", fontWeight: 600, fontSize: 13.5,
                background: authMode === "login" ? "linear-gradient(135deg,#0ea5e9,#0284c7)" : "transparent",
                color: authMode === "login" ? "#fff" : "#94a3b8",
              }}
            >Sign In</button>
            <button
              type="button"
              onClick={() => { setAuthMode("register"); setStatusMsg(""); setOtpSentMsg(""); }}
              style={{
                padding: "9px 12px", borderRadius: 7, border: "none", cursor: "pointer", fontWeight: 600, fontSize: 13.5,
                background: authMode === "register" ? "linear-gradient(135deg,#0ea5e9,#0284c7)" : "transparent",
                color: authMode === "register" ? "#fff" : "#94a3b8",
              }}
            >Sign Up</button>
          </div>

          <form onSubmit={handleAuth} style={{ display: "grid", gap: 11 }}>
            {authMode === "register" && (
              <>
                <div style={{ fontSize: 11, fontWeight: 700, color: "#38bdf8", textTransform: "uppercase", letterSpacing: "0.06em" }}>Step 1 · Your Details</div>
                <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 8 }}>
                  <input placeholder="Full Name" value={authForm.name} onChange={(e) => setAuthForm({ ...authForm, name: e.target.value })} required style={{ padding: "10px 12px", borderRadius: 8, background: "#020617", border: "1px solid #334155", color: "#f8fafc" }} />
                  <input type="tel" placeholder="Phone Number" value={authForm.phone} onChange={(e) => setAuthForm({ ...authForm, phone: e.target.value })} required style={{ padding: "10px 12px", borderRadius: 8, background: "#020617", border: "1px solid #334155", color: "#f8fafc" }} />
                </div>
              </>
            )}

            <input type="email" placeholder="Gmail Address (e.g. name@gmail.com)" value={authForm.email} onChange={(e) => setAuthForm({ ...authForm, email: e.target.value })} required style={{ padding: "10px 12px", borderRadius: 8, background: "#020617", border: "1px solid #334155", color: "#f8fafc" }} />
            <input type="password" placeholder="Password (min 12 characters)" minLength={12} maxLength={72} value={authForm.password} onChange={(e) => setAuthForm({ ...authForm, password: e.target.value })} required style={{ padding: "10px 12px", borderRadius: 8, background: "#020617", border: "1px solid #334155", color: "#f8fafc" }} />

            {authMode === "register" && (
              <>
                <div style={{ fontSize: 11, fontWeight: 700, color: "#38bdf8", textTransform: "uppercase", letterSpacing: "0.06em", marginTop: 4 }}>Step 2 · Role &amp; Dual Gmail OTP Verification</div>
                <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr 1fr", gap: 6 }}>
                  {[
                    { id: "researcher", label: "Researcher", hint: "User OTP" },
                    { id: "clinician", label: "Clinician", hint: "User + Admin OTP" },
                    { id: "admin", label: "Admin", hint: "User + Admin OTP" },
                  ].map((r) => (
                    <button
                      key={r.id}
                      type="button"
                      onClick={() => { setAuthForm({ ...authForm, role: r.id, email_otp: "", admin_otp: "" }); setOtpSentMsg(""); setStatusMsg(""); }}
                      style={{
                        padding: "9px 6px", borderRadius: 8, cursor: "pointer", textAlign: "center",
                        background: authForm.role === r.id ? "rgba(14,165,233,0.18)" : "#020617",
                        border: authForm.role === r.id ? "1.5px solid #38bdf8" : "1px solid #334155",
                        color: authForm.role === r.id ? "#e0f2fe" : "#94a3b8",
                      }}
                    >
                      <div style={{ fontWeight: 700, fontSize: 12.5 }}>{r.label}</div>
                      <div style={{ fontSize: 10, opacity: 0.8, marginTop: 2 }}>{r.hint}</div>
                    </button>
                  ))}
                </div>

                <button
                  type="button"
                  onClick={handleRequestOtp}
                  style={{ padding: "10px 12px", borderRadius: 8, cursor: "pointer", background: "#1e293b", border: "1px solid #475569", color: "#e2e8f0", fontWeight: 600, fontSize: 13 }}
                >
                  {authForm.role === "researcher" ? "Send Gmail Verification OTP" : "Send Both OTPs (Your Gmail + Admin Gmail)"}
                </button>

                <div style={{ display: "grid", gridTemplateColumns: authForm.role === "researcher" ? "1fr" : "1fr 1fr", gap: 8 }}>
                  <input
                    placeholder="User OTP (6 digits)"
                    value={authForm.email_otp}
                    onChange={(e) => setAuthForm({ ...authForm, email_otp: e.target.value.replace(/\D/g, "").slice(0, 6) })}
                    pattern="\d{6}"
                    required
                    style={{ padding: "10px 10px", borderRadius: 8, background: "#020617", border: "1px solid #334155", color: "#f8fafc", letterSpacing: "0.08em", minWidth: 0 }}
                  />
                  {authForm.role !== "researcher" && (
                    <input
                      placeholder="Admin OTP (6 digits)"
                      value={authForm.admin_otp}
                      onChange={(e) => setAuthForm({ ...authForm, admin_otp: e.target.value.replace(/\D/g, "").slice(0, 6) })}
                      pattern="\d{6}"
                      required
                      style={{ padding: "10px 10px", borderRadius: 8, background: "#020617", border: "1px solid #334155", color: "#f8fafc", letterSpacing: "0.08em", minWidth: 0 }}
                    />
                  )}
                </div>
                {authForm.role !== "researcher" && (
                  <div style={{ fontSize: 11, color: "#94a3b8" }}>
                    Admin role approval OTP is sent to <strong>bharatrajbaskar007@gmail.com</strong>.
                  </div>
                )}
              </>
            )}

            {otpSentMsg && <div style={{ background: "rgba(22,163,74,0.14)", border: "1px solid #22c55e", color: "#86efac", fontSize: 12, padding: "8px 10px", borderRadius: 8 }}>{otpSentMsg}</div>}
            {statusMsg && <div style={{ background: "rgba(220,38,38,0.14)", border: "1px solid #ef4444", color: "#fca5a5", fontSize: 12, padding: "8px 10px", borderRadius: 8 }}>{statusMsg}</div>}

            <button
              className="btn"
              type="submit"
              style={{ marginTop: 4, padding: "11px 14px", borderRadius: 8, fontWeight: 700, fontSize: 14, background: "linear-gradient(135deg,#0ea5e9,#0d9488)", border: "none", color: "#fff" }}
            >
              {authMode === "login" ? "Sign In" : `Verify OTP & Create ${authForm.role[0].toUpperCase() + authForm.role.slice(1)} Account`}
            </button>
          </form>
        </div>
      </div>
    );
  }

  const savedAssessment = selected?.latest_assessment;
  const ai = savedAssessment?.schema_version === "pgx-assessment.v1" ? savedAssessment : null;
  const decision = actionLabels.has(ai?.decision?.action) ? ai.decision : null;
  const blockReasons = Array.isArray(ai?.review_block_reasons) ? ai.review_block_reasons : [];
  const riskFlags = Array.isArray(decision?.risk_flags) ? decision.risk_flags : [];
  const safetyWarning = ai && (!decision || blockReasons.length)
    ? blockReasons.map((reason) => String(reason).replaceAll("_", " ")).join(", ") || "Decision could not be validated"
    : "";
  const hasWarfarinToolReviewFlag = riskFlags.includes("warfarin_requires_dose_tool_review");
  const isUnreviewedDoseIncrease = decision?.action === "higher_dose" && !selected?.clinician_review;
  const filteredADRs = filterRelevantADRs(ai?.adr_alerts, selected?.lab_results, selected?.symptoms);

  return (
    <div className="app-shell">
      <header className="topbar no-print">
        <div>
          <strong style={{ fontSize: 16 }}>PGxAI Clinical Decision Support</strong>{" "}
          <span className="pill" title={loadedModel?.adapter_sha256}>
            {loadedModel ? `${loadedModel.base_model} · ${loadedModel.checkpoint} (model)` : (modelMode === "unavailable" ? "AI service unavailable" : "Rules & warfarin only (no LLM loaded)")}
          </span>
        </div>
        <div style={{ display: "flex", gap: 10, alignItems: "center" }}>
          <span style={{ fontSize: 13, color: "#94a3b8" }}>{user?.name || user?.email || "User"} ({user?.role})</span>
          <button className="btn secondary" onClick={() => setShowNewPat(!showNewPat)}>+ Register Patient</button>
          <button className="btn secondary" onClick={logout}>Sign Out</button>
        </div>
      </header>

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
            <p style={{ color: "#94a3b8", marginTop: 8 }}>Querying Knowledge Graph &amp; Running AI Model</p>
          </div>
        </div>
      )}

      <div className="layout">
        <aside className="no-print">
          <div className="card">
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 8 }}>
              <strong>Patient Cohort ({patients.length})</strong>
            </div>
            <input
              placeholder="Search ID, name, gene..."
              value={search}
              onChange={(e) => handleSearchChange(e.target.value)}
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

        <main>
          <div className="banner-disclaimer">
            <strong>Research &amp; Clinical Safety Notice:</strong> AI outputs are evidence-grounded research decision support only and <strong>NOT</strong> medical prescriptions. A qualified clinician must review and approve all clinical decisions.
            {isPublicDemoHost() && <div style={{ marginTop: 4 }}><strong>Research demo - enter no real patient data.</strong></div>}
          </div>

          {errorMsg && (
            <div className="error-banner no-print" role="alert">
              <strong>Error:</strong> {errorMsg}
            </div>
          )}

          {statusMsg && <div className="card no-print" style={{ padding: "8px 12px", borderColor: "#38bdf8", marginBottom: 12 }}>{statusMsg}</div>}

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
              <div style={{ fontSize: 11.5, fontWeight: 400, marginTop: 4, color: "#fee2e2" }}>
                Automated rule scope notice: only <strong>INR</strong> (plain numeric value) and a fixed list of <strong>bleeding keywords</strong> are checked automatically. Other symptoms (e.g. bruising, hemoptysis), unit-suffixed INR strings (e.g. "4.1 ratio"), other labs, drug interactions, and comorbidities are NOT automatically screened.
              </div>
            </div>
          )}

          {isUnreviewedDoseIncrease && (
            <div className="error-banner" role="alert">
              <strong>Preliminary Dose-Increase Recommendation — Not Final:</strong> A dose increase (<code>higher_dose</code>) must never be treated as final without explicit clinician review and sign-off.
            </div>
          )}

          {hasWarfarinToolReviewFlag && (
            <div className="banner-disclaimer" role="note">
              <strong>Warfarin Dose-Direction Caution:</strong> Warfarin dose direction from the model is <strong>not validated</strong> (the model scored 0/8 on the IWPC warfarin endpoint in Phase 10). Deterministic dosing-tool review is required; this prototype makes no claim of clinical safety for warfarin dosing.
            </div>
          )}

          {showNewPat && (
            <div className="card no-print">
              <h3 style={{ marginTop: 0 }}>Register New Patient</h3>
              <form onSubmit={createPatient} className="grid-2">
                <input placeholder="Patient Name" value={newPat.name} onChange={(e) => setNewPat({ ...newPat, name: e.target.value })} required />
                <input type="number" placeholder="Age" value={newPat.age} onChange={(e) => setNewPat({ ...newPat, age: e.target.value })} required />
                <select value={newPat.sex} onChange={(e) => setNewPat({ ...newPat, sex: e.target.value })}>
                  <option value="Unknown">Select Sex (Optional)</option>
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
                    <div className="patient-meta">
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
                      {(Array.isArray(selected.medical_history) ? selected.medical_history : []).map((h, i) => <span key={i} className="pill">{h}</span>)}
                    </div>
                    <h3 style={{ marginTop: 18 }}>Current Medications</h3>
                    <input value={medEdit} onChange={(e) => setMedEdit(e.target.value)} />
                    <button className="btn secondary" style={{ marginTop: 8 }} onClick={saveMeds}>Update Medications</button>
                  </div>

                  <div className="card">
                    <h3>Genetic Information</h3>
                    <p className="muted-note" style={{ fontSize: 11, marginBottom: 10 }}>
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
                    <textarea rows={4} value={labEdit} onChange={(e) => { setLabEdit(e.target.value); setLabErrorMsg(""); }} placeholder='{"INR": 2.5, "eGFR": 75, "ALT": 25}' />
                    {labErrorMsg && (
                      <div className="error-banner no-print" role="alert" style={{ marginTop: 8, marginBottom: 4 }}>
                        <strong>Error:</strong> {labErrorMsg}
                      </div>
                    )}
                    <button className="btn secondary" style={{ marginTop: 8 }} onClick={saveLabs}>Save Laboratory Results</button>
                  </div>
                </div>
              )}

              {tab === "assessment" && (
                <div className="card">
                  <h3>AI Clinical Assessment &amp; Evidence-Supported Plan</h3>
                  {!ai ? (
                    <p className="muted-note">No AI assessment generated yet. Click "Run AI Clinical Assessment".</p>
                  ) : (
                    <>
                      <div style={{ display: "flex", flexWrap: "wrap", gap: 8, marginBottom: 12 }}>
                        {decision && (
                          <span className={`pill ${decision.action === "avoid" ? "risk" : "ok"}`} style={{ fontSize: 14, padding: "6px 12px" }}>
                            Action: {decision.action.toUpperCase()}
                          </span>
                        )}
                        <span className="pill ok">Tool Calls: {ai.num_tool_calls || 0}</span>
                        <span className="pill">Tokens: {ai.tokens_total || 0}</span>
                        <span className="pill">Latency: {ai.latency_sec || 0}s</span>
                        {riskFlags.length > 0 && (
                          <span className="pill risk">⚠️ Risk Flags: {riskFlags.join(", ")}</span>
                        )}
                      </div>

                      {Array.isArray(decision?.evidence) && decision.evidence.length > 0 && (
                        <div className="card report-evidence-box" style={{ marginBottom: 12 }}>
                          <h4>Evidence from Knowledge Graph:</h4>
                          <ul style={{ marginLeft: 20, fontSize: 13 }}>
                            {decision.evidence.map((triple, i) => {
                              const [entity, relation, target] = Array.isArray(triple) ? triple : ["", "", ""];
                              return (
                                <li key={i} style={{ marginBottom: 6 }}>
                                  <strong>{entity}</strong> → {relation} → <strong>{target}</strong>
                                </li>
                              );
                            })}
                          </ul>
                        </div>
                      )}

                      <div className="grid-2">
                        <div className="card"><h4>Assessment</h4><div className="pre">{decision && decision.assessment && typeof decision.assessment === "object" ?
                          Object.entries(decision.assessment).map(([gene, status]) => `${gene}: ${status}`).join("\n")
                          : "No validated decision"}</div></div>
                        <div className="card"><h4>Model output</h4><div className="pre">{formatModelNarrative(ai.response)}</div></div>
                        <div className="card" style={{ borderColor: "#ef4444" }}><h4>Review</h4><div className="pre">{safetyWarning || ai.research_disclaimer || ""}</div></div>
                      </div>
                      {ai.evidence_scope && (
                        <p>Evidence lookup covered {ai.evidence_scope.medications_checked ?? 0} of {ai.evidence_scope.medications_total ?? 0} medications.
                          {ai.evidence_scope.results_capped && " Results were capped."}</p>
                      )}

                      <h4>Graph Tool Call Trace</h4>
                      {(Array.isArray(ai.tool_calls) ? ai.tool_calls : []).map((tc, i) => (
                        <div key={i} className="pill" style={{ marginRight: 6, marginBottom: 6, fontSize: 12 }}>
                          {tc?.name || "tool"}({formatToolArgs(tc?.arguments).slice(0, 40)}...) · {tc?.result?.latency_ms ?? "—"}ms
                        </div>
                      ))}
                    </>
                  )}
                </div>
              )}

              {tab === "graph" && (
                <div className="card">
                  <h3>Interactive Knowledge Graph Path Viewer</h3>
                  <div style={{ minHeight: 600, border: "1px solid #2a3a5f", borderRadius: 8, overflow: "hidden" }}>
                    <GraphViewer
                      subgraph={ai?.subgraph || { nodes: [], edges: [] }}
                      agentPath={Array.isArray(ai?.tool_calls) ? ai.tool_calls : []}
                      patientGenotype={selected?.genotype || {}}
                    />
                  </div>

                  <h4 style={{ marginTop: 16 }}>Drug-Gene Interactions (from Evidence Graph)</h4>
                  {(Array.isArray(ai?.drug_gene_interactions) ? ai.drug_gene_interactions : []).length === 0 ? (
                    <p className="muted-note" style={{ fontSize: 13 }}>Run AI assessment to populate drug-gene links.</p>
                  ) : (
                    <div className="grid-2">
                      {(Array.isArray(ai?.drug_gene_interactions) ? ai.drug_gene_interactions : []).map((dgi, i) => (
                        <div key={i} className="card dgi-card">
                          <strong className="dgi-gene">{dgi?.gene || "Gene"}</strong> → <strong className="dgi-drug">{dgi?.drug || "Drug"}</strong>
                          <div className="muted-note" style={{ fontSize: 12, marginTop: 4 }}>
                            Source: {dgi?.source || "Unknown"} · Attributes: {formatToolArgs(dgi?.attributes || {}).slice(0, 60)}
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
                    <h3>Adverse Drug Reaction Alerts (OnSIDES v3.1.1 · Personalized)</h3>
                    <p className="muted-note" style={{ fontSize: 12, marginBottom: 10 }}>
                      Filtered for relevance to patient symptoms and labs. Generic/noisy terms excluded.
                    </p>
                    {filteredADRs.length === 0 ? (
                      <p className="muted-note" style={{ fontSize: 13 }}>Run AI assessment to fetch ADR alerts for current medications.</p>
                    ) : (
                      filteredADRs.map((a, i) => (
                        <div key={i} className={`adr-card ${a.relevant ? "relevant" : ""}`}>
                          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                            <div>
                              <span className="pill risk">{a?.drug || "Drug"}</span>{" "}
                              <strong style={{ fontSize: 14 }}>{a?.adverse_effect || "Adverse effect"}</strong>
                            </div>
                            {a.relevant && (
                              <span className="pill ok" style={{ fontSize: 11 }}>✓ Relevant to this patient</span>
                            )}
                          </div>
                          <div className="muted-note" style={{ fontSize: 11.5, marginTop: 4 }}>
                            Source: {a?.source || "Unknown"} · Reports: {a?.attributes?.label_count ?? "N/A"}
                          </div>
                        </div>
                      ))
                    )}
                  </div>

                  <div className="card">
                    <h3>Previous Visit History</h3>
                    {(Array.isArray(selected.past_visits) ? selected.past_visits : []).map((v, i) => (
                      <div key={i} style={{ padding: "8px 0", borderBottom: "1px solid #2a3a5f", fontSize: 13 }}>
                        <strong className="visit-date">{v?.date || "Visit"}</strong>: {v?.note || String(v)}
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
                  <h3>Clinician review and research report</h3>
                  <div className="no-print">
                    <input type="email" aria-label="Clinician email" placeholder="Clinician email" value={reviewerEmail}
                      onChange={e => setReviewerEmail(e.target.value)} />
                    <button className="btn secondary" onClick={sharePatient} disabled={!reviewerEmail.trim()}>Share with clinician</button>
                  </div>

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
                          <option value="modified">Changes requested</option>
                          <option value="rejected">Rejected / Deferred</option>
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
                          disabled={!["clinician", "admin"].includes(user?.role) || !ai?.version || Boolean(selected.clinician_review) ||
                            !reviewForm.notes.trim() || reviewForm.status === "pending" ||
                            Boolean(safetyWarning && reviewForm.status !== "rejected" && (!reviewForm.override || reviewForm.override_reason.trim().length < 5))}
                        >
                          Submit Clinician Sign-Off
                        </button>
                        <button
                          className="btn secondary"
                          onClick={() => setReviewForm({ status: "pending", notes: "", override: false, override_reason: "" })}
                        >
                          Clear Form
                        </button>
                      </div>

                      {canSignOff(user?.role) && safetyWarning && reviewForm.status !== "rejected" && (
                        <div style={{ background: "#3b1d1d", border: "1px solid #ef4444", padding: 10, borderRadius: 6 }}>
                          <label style={{ display: "flex", alignItems: "center", gap: 8, fontSize: 12.5 }}>
                            <input
                              type="checkbox"
                              checked={Boolean(reviewForm.override)}
                              onChange={(e) => setReviewForm({ ...reviewForm, override: e.target.checked })}
                              style={{ width: "auto" }}
                            />
                            Clinician override safety block (logged in patient record)
                          </label>
                          {reviewForm.override && (
                            <textarea
                              rows={2}
                              placeholder="Required override reason (min 5 characters)..."
                              value={reviewForm.override_reason}
                              onChange={(e) => setReviewForm({ ...reviewForm, override_reason: e.target.value })}
                              style={{ marginTop: 8, width: "100%" }}
                            />
                          )}
                        </div>
                      )}

                      {!reviewForm.notes.trim() && (
                        <p style={{ color: "#fca5a5", fontSize: 12, margin: 0 }}>
                          ⚠️ Clinician notes are required before submission.
                        </p>
                      )}
                    </div>
                  </div>

                  <div className="card report-card">
                    <h4>Final Pharmacogenomics Consultation Report</h4>
                    <p><strong>Patient:</strong> {selected.name} ({selected.patient_id}) | Age {selected.age}, {selected.sex}</p>
                    <p><strong>Genotype:</strong> {selected.star_allele}</p>
                    <p><strong>Medications:</strong> {(Array.isArray(selected.current_medications) ? selected.current_medications : []).join(", ")}</p>

                    <h4 style={{ marginTop: 16 }}>AI Assessment:</h4>
                    {decision && (
                      <div className="report-action-row" style={{ display: "flex", flexWrap: "wrap", gap: 6, marginBottom: 10 }}>
                        <span className={`pill report-action-badge ${decision.action === "avoid" ? "risk" : "ok"}`}>
                          Action: {decision.action.toUpperCase()}
                        </span>
                        {riskFlags.length > 0 && (
                          <span className="pill risk report-risk-flags">
                            Risk Flags: {riskFlags.join(", ")}
                          </span>
                        )}
                      </div>
                    )}
                    {Array.isArray(decision?.evidence) && decision.evidence.length > 0 && (
                      <div className="report-evidence-box">
                        <strong>Evidence from Knowledge Graph:</strong>
                        <ul style={{ margin: "6px 0 0 18px", fontSize: 12.5 }}>
                          {decision.evidence.map((triple, i) => {
                            const [entity, relation, target] = Array.isArray(triple) ? triple : ["", "", ""];
                            return (
                              <li key={i}>
                                <strong>{entity}</strong> → {relation} → <strong>{target}</strong>
                              </li>
                            );
                          })}
                        </ul>
                      </div>
                    )}
                    <div className="pre report-json-block">{formatModelNarrative(ai?.response) || "No AI assessment generated yet."}</div>

                    <hr className="report-hr" />

                    <p>
                      <strong>Clinician Sign-off:</strong>{" "}
                      <span className={`pill ${reviewStatusUnknown ? "risk" : (selected.clinician_review?.status === "approved" ? "ok" : "warn")}`}>
                        {reviewStatusUnknown
                          ? "STATUS UNAVAILABLE — REFRESH"
                          : (selected.clinician_review?.status || "pending").toUpperCase()}
                      </span>{" "}
                      {selected.clinician_review?.reviewed_by && `by ${selected.clinician_review.reviewed_by}`}
                    </p>
                    {selected.clinician_review?.notes && (
                      <div className="report-notes-box">
                        <strong>Clinician Notes:</strong>
                        <p style={{ marginTop: 6, marginBottom: 0 }}>{selected.clinician_review.notes}</p>
                      </div>
                    )}

                    <div className="report-prototype-footer">
                      <strong>⚠️ RESEARCH PROTOTYPE - NOT FOR CLINICAL USE</strong>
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
    </div>
  );
}
