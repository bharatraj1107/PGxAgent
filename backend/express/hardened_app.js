"use strict";

const zlib = require("node:zlib");
const express = require("express");
const jwt = require("jsonwebtoken");
const mongoose = require("mongoose");
const { createApp, models } = require("./app");

// Repo sources (api_drug.json, evidence_graph.pkl) contain "warfarin" and "s-warfarin".
// Include standard clinical brand names ("coumadin", "jantoven") strictly as word-boundary aliases.
const WARFARIN_RE = /\b(?:warfarin|s-warfarin|coumadin|jantoven)\b/i;
const BLEED_TERMS_RE = /\b(?:epistaxis|hemorrhage|haemorrhage|bleeding|melena|hematuria|haematuria|hematemesis)\b/i;
const NEGATION_RE = /\b(?:no|not|denies|denied|without|negative\s+for|absent|ruled\s+out|no\s+evidence\s+of|no\s+signs?\s+of|resolved)\b/i;
const WARFARIN_FLAG = "warfarin_requires_dose_tool_review";

function isWarfarinPatient(patientLike, decision) {
  const candidates = [];
  if (typeof patientLike?.target_drug === "string") candidates.push(patientLike.target_drug);
  if (Array.isArray(patientLike?.current_medications)) candidates.push(...patientLike.current_medications);
  if (typeof decision?.drug === "string") candidates.push(decision.drug);
  return candidates.some((c) => typeof c === "string" && WARFARIN_RE.test(c));
}

function extractInr(labResults) {
  if (!labResults || typeof labResults !== "object" || Array.isArray(labResults)) return NaN;
  for (const [k, v] of Object.entries(labResults)) {
    if (String(k).trim().toLowerCase() === "inr") {
      if (typeof v === "number") return Number.isFinite(v) ? v : NaN;
      if (typeof v === "string" && v.trim() !== "") {
        const parsed = Number(v.trim());
        return Number.isFinite(parsed) ? parsed : NaN;
      }
      return NaN;
    }
  }
  return NaN;
}

function hasActiveBleedingText(patientLike) {
  const parts = [];
  if (typeof patientLike?.symptoms === "string") parts.push(patientLike.symptoms);
  if (typeof patientLike?.clinical_indication === "string") parts.push(patientLike.clinical_indication);
  if (Array.isArray(patientLike?.medical_history)) {
    for (const h of patientLike.medical_history) if (typeof h === "string") parts.push(h);
  }
  if (Array.isArray(patientLike?.past_visits)) {
    for (const v of patientLike.past_visits) {
      if (typeof v === "string") parts.push(v);
      else if (v && typeof v.note === "string") parts.push(v.note);
    }
  }
  const combined = parts.join(" ; ");
  const clauses = combined.split(/[.;,\n\r()]+|\b(?:with|and|but)\b/i);
  for (const rawClause of clauses) {
    const clause = rawClause.trim();
    if (!clause) continue;
    const match = BLEED_TERMS_RE.exec(clause);
    if (!match) continue;
    const prefix = clause.slice(0, match.index);
    if (NEGATION_RE.test(prefix)) continue;
    return true;
  }
  return false;
}

function evaluateWarfarinSafety(patientLike, decision) {
  if (!isWarfarinPatient(patientLike, decision)) {
    return { isWarfarin: false, blockReasons: [], riskFlagsToAdd: [] };
  }
  const blockReasons = [];
  const inr = extractInr(patientLike?.lab_results);
  if (Number.isFinite(inr) && inr > 3.5) {
    blockReasons.push("warfarin_high_inr");
  }
  if (hasActiveBleedingText(patientLike)) {
    blockReasons.push("warfarin_active_bleeding");
  }
  const riskFlagsToAdd = decision && typeof decision === "object" ? [WARFARIN_FLAG] : [];
  return { isWarfarin: true, blockReasons, riskFlagsToAdd };
}

function applyWarfarinAssessmentEnrichment(assessmentData, patientPayload) {
  if (!assessmentData || typeof assessmentData !== "object") return assessmentData;
  const safety = evaluateWarfarinSafety(patientPayload, assessmentData.decision);
  if (!safety.isWarfarin) return assessmentData;

  const existingBlocks = Array.isArray(assessmentData.review_block_reasons)
    ? [...assessmentData.review_block_reasons]
    : [];
  for (const r of safety.blockReasons) {
    if (!existingBlocks.includes(r)) existingBlocks.push(r);
  }
  assessmentData.review_block_reasons = existingBlocks;

  if (assessmentData.decision && typeof assessmentData.decision === "object") {
    const flags = Array.isArray(assessmentData.decision.risk_flags)
      ? [...assessmentData.decision.risk_flags]
      : [];
    for (const fl of safety.riskFlagsToAdd) {
      if (!flags.includes(fl) && flags.length < 20) flags.push(fl);
    }
    assessmentData.decision = { ...assessmentData.decision, risk_flags: flags };
  }
  return assessmentData;
}

function projectPatientSummary(p) {
  if (!p || typeof p !== "object") return p;
  const doc = typeof p.toObject === "function" ? p.toObject() : p;
  const la = doc.latest_assessment && typeof doc.latest_assessment === "object"
    ? {
        version: doc.latest_assessment.version ?? null,
        schema_version: doc.latest_assessment.schema_version ?? null,
        review_block_reasons: Array.isArray(doc.latest_assessment.review_block_reasons)
          ? doc.latest_assessment.review_block_reasons
          : [],
        decision: doc.latest_assessment.decision && typeof doc.latest_assessment.decision === "object"
          ? {
              action: doc.latest_assessment.decision.action ?? null,
              drug: doc.latest_assessment.decision.drug ?? null,
            }
          : null,
      }
    : null;
  return {
    _id: doc._id,
    patient_id: doc.patient_id,
    name: doc.name,
    age: doc.age,
    sex: doc.sex,
    gene: doc.gene,
    star_allele: doc.star_allele,
    target_drug: doc.target_drug,
    clinician_review: doc.clinician_review && typeof doc.clinician_review === "object"
      ? { status: doc.clinician_review.status }
      : null,
    latest_assessment: la,
  };
}

function gzipResponseMiddleware(req, res, next) {
  const accept = req.headers["accept-encoding"] || "";
  if (!/\bgzip\b/i.test(accept)) return next();

  const origSend = res.send.bind(res);
  res.send = function (body) {
    if (res.headersSent || body === undefined || body === null) return origSend(body);
    if (res.getHeader("Content-Encoding")) return origSend(body);
    const buf = Buffer.isBuffer(body) ? body : Buffer.from(typeof body === "string" ? body : String(body), "utf8");
    const gz = zlib.gzipSync(buf);
    res.setHeader("Content-Encoding", "gzip");
    res.setHeader("Vary", "Accept-Encoding");
    res.removeHeader("Content-Length");
    return origSend(gz);
  };
  next();
}

function wrapAiClient(ai) {
  if (!ai) return ai;
  return {
    get: (...args) => ai.get(...args),
    post: async (url, data, config) => {
      const resp = await ai.post(url, data, config);
      if (url === "/assess" && resp && resp.data) {
        applyWarfarinAssessmentEnrichment(resp.data, data);
      }
      return resp;
    },
  };
}

function createHardenedApp({ connection, jwtSecret, ai, reportError = () => {} }) {
  const { User, Patient } = models(connection);
  const innerApp = createApp({ connection, jwtSecret, ai: wrapAiClient(ai), reportError });
  const outer = express();
  outer.disable("x-powered-by");

  const allowedOrigins = new Set([
    "https://pgxagent-2.onrender.com",
    "http://127.0.0.1:5173",
    "http://localhost:5173",
    ...String(process.env.CORS_ORIGIN || "").split(",").map((s) => s.trim()).filter(Boolean),
  ]);
  outer.use((req, res, next) => {
    const origin = req.headers.origin;
    if (origin && allowedOrigins.has(origin)) {
      res.setHeader("Access-Control-Allow-Origin", origin);
      res.setHeader("Vary", "Origin");
      res.setHeader("Access-Control-Allow-Methods", "GET,POST,PUT,PATCH,DELETE,OPTIONS");
      res.setHeader("Access-Control-Allow-Headers", "Content-Type,Authorization");
    }
    if (req.method === "OPTIONS") {
      return res.sendStatus(204);
    }
    return next();
  });

  outer.use(gzipResponseMiddleware);

  // F-006: Strip heavy nested fields on cohort list / search responses
  outer.use((req, res, next) => {
    if (req.method === "GET" && req.path === "/api/patients") {
      const origJson = res.json.bind(res);
      res.json = (body) => {
        if (res.statusCode === 200 && Array.isArray(body)) {
          return origJson(body.map(projectPatientSummary));
        }
        return origJson(body);
      };
    }
    next();
  });

  // F-005: Defense-in-depth warfarin safety check on POST /api/patients/:id/approve
  // Covers pre-seeded or direct assessments even if not routed through /assess.
  outer.post("/api/patients/:id/approve", express.json({ limit: "64kb" }), async (req, res, next) => {
    try {
      const body = req.body;
      if (!body || typeof body !== "object" || body.status === "rejected" || !["approved", "modified"].includes(body.status)) {
        return next();
      }
      const header = req.get("Authorization") || "";
      if (!header.startsWith("Bearer ") || header.length > 2048) return next();
      let claims;
      try {
        claims = jwt.verify(header.slice(7), jwtSecret, { issuer: "pgx-research", audience: "pgx-app", algorithms: ["HS256"] });
      } catch {
        return next();
      }
      if (!mongoose.isObjectIdOrHexString(claims.sub)) return next();
      const user = await User.findOne({ _id: claims.sub, credential_version: 2 });
      if (!user || user.role !== "clinician") return next();
      const patient = await Patient.findOne({
        patient_id: req.params.id,
        $or: [{ owner_id: user._id }, { clinician_ids: user._id }],
      });
      if (!patient || !patient.latest_assessment || patient.clinician_review) return next();
      const assessment = patient.latest_assessment;
      if (assessment.version !== body.assessment_version || assessment.chart_revision + 1 !== patient.revision) {
        return next();
      }
      const safety = evaluateWarfarinSafety(patient.toObject(), assessment.decision);
      if (safety.blockReasons.length > 0) {
        return res.status(422).json({ error: "Invalid or uncertain assessment may only be rejected" });
      }
      return next();
    } catch {
      return next();
    }
  });

  // Forward Express JSON parse / payload-limit errors inside approve check consistently with app.js
  outer.use((err, _req, res, next) => {
    if (err && err.status === 413) return res.status(413).json({ error: "Request too large" });
    if (err && (err.status === 400 || err.type === "entity.parse.failed")) return res.status(400).json({ error: "Invalid request" });
    return next(err);
  });

  outer.use(innerApp);
  return outer;
}

module.exports = {
  createHardenedApp,
  evaluateWarfarinSafety,
  applyWarfarinAssessmentEnrichment,
  projectPatientSummary,
  hasActiveBleedingText,
  extractInr,
  isWarfarinPatient,
  WARFARIN_FLAG,
};
