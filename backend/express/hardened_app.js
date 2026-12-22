"use strict";

const zlib = require("node:zlib");
const express = require("express");
const jwt = require("jsonwebtoken");
const mongoose = require("mongoose");
const { createApp, models } = require("./app");
const safetyRules = require("../../shared/safety_rules.json");

const escapeRe = (s) => String(s).replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
const VKA_RE = new RegExp(`\\b(?:${safetyRules.vitamin_k_antagonists.map(escapeRe).join("|")})\\b`, "i");
const ANTICOAG_RE = new RegExp(`\\b(?:${safetyRules.anticoagulants.map(escapeRe).join("|")})\\b`, "i");
const BLEED_TERMS_RE = new RegExp(`\\b(?:${safetyRules.bleeding_terms.map(escapeRe).join("|")})\\b`, "i");
const NEGATION_RE = new RegExp(`\\b(?:${safetyRules.negation_terms.join("|")})\\b`, "i");
const HISTORICAL_RE = new RegExp(`\\b(?:${safetyRules.historical_patterns.join("|")})\\b`, "i");
const WARFARIN_FLAG = "warfarin_requires_dose_tool_review";
const REASON_CODES = safetyRules.reason_codes;
const INR_LIMIT = Number(safetyRules.inr_upper_limit);

function isWarfarinPatient(patientLike, decision) {
  const candidates = [];
  if (typeof patientLike?.target_drug === "string") candidates.push(patientLike.target_drug);
  if (Array.isArray(patientLike?.current_medications)) candidates.push(...patientLike.current_medications);
  if (typeof decision?.drug === "string") candidates.push(decision.drug);
  return candidates.some((c) => typeof c === "string" && VKA_RE.test(c));
}

function isAnticoagulantPatient(patientLike, decision) {
  const candidates = [];
  if (typeof patientLike?.target_drug === "string") candidates.push(patientLike.target_drug);
  if (Array.isArray(patientLike?.current_medications)) candidates.push(...patientLike.current_medications);
  if (typeof decision?.drug === "string") candidates.push(decision.drug);
  return candidates.some((c) => typeof c === "string" && ANTICOAG_RE.test(c));
}

function extractInrStatus(labResults) {
  if (!labResults || typeof labResults !== "object" || Array.isArray(labResults)) return { value: NaN, present: false };
  for (const [k, v] of Object.entries(labResults)) {
    if (String(k).trim().toLowerCase() === "inr") {
      if (v === null || v === undefined || (typeof v === "string" && v.trim() === "")) return { value: NaN, present: false };
      const parsed = typeof v === "number" ? v : Number(String(v).trim());
      return { value: Number.isFinite(parsed) ? parsed : NaN, present: true };
    }
  }
  return { value: NaN, present: false };
}

function extractInr(labResults) {
  return extractInrStatus(labResults).value;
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
    if (HISTORICAL_RE.test(clause)) continue;
    return true;
  }
  return false;
}

function evaluateWarfarinSafety(patientLike, decision) {
  const onVka = isWarfarinPatient(patientLike, decision);
  const onAnticoag = onVka || isAnticoagulantPatient(patientLike, decision);
  if (!onAnticoag) {
    return { isWarfarin: false, blockReasons: [], riskFlagsToAdd: [] };
  }
  const blockReasons = [];
  const { value: inr, present: inrPresent } = extractInrStatus(patientLike?.lab_results);
  const inrUnreadable = onVka && inrPresent && !Number.isFinite(inr);
  const highInr = onVka && Number.isFinite(inr) && inr > INR_LIMIT;
  const activeBleeding = hasActiveBleedingText(patientLike);
  if (highInr || activeBleeding || inrUnreadable) {
    blockReasons.push(REASON_CODES.critical_lab);
    if (inrUnreadable) blockReasons.push(REASON_CODES.unreadable_inr);
    if (highInr) blockReasons.push(REASON_CODES.high_inr);
    if (activeBleeding) blockReasons.push(REASON_CODES.active_bleeding);
  }
  const riskFlagsToAdd = onVka && decision && typeof decision === "object" ? [WARFARIN_FLAG] : [];
  return { isWarfarin: onVka, blockReasons, riskFlagsToAdd };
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
    // F4: Security headers on all Express responses
    res.setHeader("Content-Security-Policy", "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self' https://pgxagent-1.onrender.com http://127.0.0.1:4000; frame-ancestors 'none'");
    res.setHeader("X-Frame-Options", "DENY");
    res.setHeader("X-Content-Type-Options", "nosniff");
    res.setHeader("Referrer-Policy", "strict-origin-when-cross-origin");
    if (req.secure || req.headers["x-forwarded-proto"] === "https") {
      res.setHeader("Strict-Transport-Security", "max-age=31536000; includeSubDomains");
    }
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

  // F2: Policy C unified — remove stale role !== "clinician" bypass in hardened_app.js.
  // Both clinician and admin are evaluated identically by app.js eligibleForReview + required override reason.
  // (No silent skip for admin, no hidden unconditional block for clinician.)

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
