"use strict";

const crypto = require("node:crypto");
const express = require("express");
const mongoose = require("mongoose");
const bcrypt = require("bcryptjs");
const jwt = require("jsonwebtoken");
const axios = require("axios");
const Ajv = require("ajv");
const schema = require("../../shared/assessment.schema.json");
const reference = require("../../shared/reference-model.json");

const schemaVersion = "pgx-assessment.v1";
const decisionValid = new Ajv().compile(schema);
const deterministicSources = new Set(["cpic_rule_engine", "iwpc_warfarin", "ridge_warfarin", "ensemble_warfarin"]);
const issuer = "pgx-research";
const audience = "pgx-app";
const object = value => value !== null && typeof value === "object" && !Array.isArray(value);
const str = (value, max, min = 0) => typeof value === "string" && value.trim().length >= min && value.length <= max;
const fields = (value, allowed) => object(value) && Object.keys(value).every(key => allowed.includes(key));
const textArray = value => Array.isArray(value) && value.length <= 30 && value.every(x => str(x, 500, 1));
const scalarMap = value => object(value) && Object.keys(value).length <= 50 &&
  Object.entries(value).every(([key, item]) => /^[a-zA-Z0-9][a-zA-Z0-9 _:/-]{0,63}$/.test(key) &&
    (item === null || str(item, 300) || typeof item === "boolean" || Number.isFinite(item)));
const credentials = body => str(body.email, 254, 3) && /^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(body.email) &&
  str(body.password, 72, 12) && Buffer.byteLength(body.password) <= 72;
const patientData = ["name", "age", "sex", "ancestry_population", "symptoms", "lab_results", "genotype", "gene",
  "star_allele", "target_drug", "clinical_indication", "current_medications", "medical_history", "past_visits"];
const textLimits = {name: 120, sex: 32, ancestry_population: 100, symptoms: 1000, gene: 160,
  star_allele: 200, target_drug: 128, clinical_indication: 250};

function models(connection) {
  const mixed = mongoose.Schema.Types.Mixed;
  const userSchema = new mongoose.Schema({
    name: {type: String, required: true},
    email: {type: String, required: true, unique: true},
    phone: {type: String, default: ""},
    passwordHash: {type: String, required: true, select: false},
    credential_version: Number,
    token_version: {type: Number, default: 0},
    role: {type: String, enum: ["clinician", "researcher", "admin"], default: "researcher"},
  }, {timestamps: true, strict: "throw"});
  const patientSchema = new mongoose.Schema({
    patient_id: {type: String, required: true, unique: true},
    owner_id: {type: mongoose.Schema.Types.ObjectId, required: true, index: true},
    clinician_ids: [{type: mongoose.Schema.Types.ObjectId}],
    revision: {type: Number, default: 0, required: true},
    name: {type: String, required: true, maxLength: 120},
    age: {type: Number, required: true, min: 0, max: 130},
    sex: {type: String, default: "Unknown"}, ancestry_population: {type: String, default: "Unknown"},
    symptoms: {type: String, default: ""}, lab_results: {type: mixed, default: {}}, genotype: {type: mixed, default: {}},
    gene: {type: String, default: ""}, star_allele: {type: String, default: ""},
    target_drug: {type: String, default: ""}, clinical_indication: {type: String, default: ""},
    current_medications: {type: [String], default: []}, medical_history: {type: [String], default: []},
    past_visits: {type: [{date: String, note: String, _id: false}], default: []},
    latest_assessment: {type: mixed, default: null},
    clinician_review: {type: mixed, default: null},
    review_history: {type: [mixed], default: [], select: false},
  }, {timestamps: true, strict: "throw"});
  const otpSchema = new mongoose.Schema({
    email: {type: String, required: true, index: true},
    role: {type: String, enum: ["researcher", "clinician", "admin"], required: true},
    purpose: {type: String, enum: ["email_verify", "admin_role_approval"], required: true},
    otpHash: {type: String, required: true},
    attempts: {type: Number, default: 0},
    used: {type: Boolean, default: false},
    expiresAt: {type: Date, required: true, index: {expires: 0}},
  }, {timestamps: true, strict: "throw"});
  const auditLogSchema = new mongoose.Schema({
    user_id: {type: String, default: null, index: true},
    role: {type: String, default: null},
    action: {type: String, required: true, index: true},
    patient_id: {type: String, default: null, index: true},
    ip: {type: String, default: ""},
    timestamp: {type: Date, default: Date.now, immutable: true},
  }, {strict: "throw", versionKey: false});
  return {
    User: connection.models.User || connection.model("User", userSchema),
    Patient: connection.models.Patient || connection.model("Patient", patientSchema),
    OtpChallenge: connection.models.OtpChallenge || connection.model("OtpChallenge", otpSchema),
    AuditLog: connection.models.AuditLog || connection.model("AuditLog", auditLogSchema),
  };
}

// F2: Single Policy C sign-off helper shared across Express checks.
const canSignOff = role => role === "clinician" || role === "admin";

function validAssessment(value) {
  if (!object(value) || value.schema_version !== schemaVersion) return false;
  const isDeterministic = deterministicSources.has(value.routing_source);
  const matchesReferenceModel = object(value.model) &&
    value.model.base_model === reference.base_model && value.model.checkpoint === reference.checkpoint &&
    value.model.adapter_sha256 === reference.adapter_sha256;
  const modelOk = isDeterministic ? (value.model === null || matchesReferenceModel) : matchesReferenceModel;
  return modelOk &&
    str(value.response, 20000) && textArray(value.review_block_reasons) &&
    ((value.decision === null && value.review_block_reasons.length > 0) || decisionValid(value.decision));
}

function eligibleForReview(assessment) {
  if (!validAssessment(assessment) || !assessment.decision || assessment.review_block_reasons.length) return false;
  const decision = assessment.decision;
  if (decision.action === "insufficient_data" || decision.evidence.length === 0) return false;
  return ![...Object.values(decision.assessment), ...decision.risk_flags].some(value =>
    /unknown|uncertain|indeterminate|missing|confirm|insufficient|unresolved/i.test(value));
}

function createApp({connection, jwtSecret, ai, reportError = () => {}}) {
  if (!jwtSecret || Buffer.byteLength(jwtSecret) < 32) throw new Error("JWT_SECRET must be at least 32 bytes");
  const {User, Patient, OtpChallenge, AuditLog} = models(connection);
  const hashOtp = code => crypto.createHash("sha256").update(String(code)).digest("hex");
  const safeEqualHex = (a, b) => {
    const ba = Buffer.from(String(a || ""), "hex");
    const bb = Buffer.from(String(b || ""), "hex");
    return ba.length > 0 && ba.length === bb.length && crypto.timingSafeEqual(ba, bb);
  };
  const logAudit = (req, action, {patient_id = null, user = null} = {}) => {
    const actor = user || req?.user || null;
    AuditLog.create({
      user_id: actor?._id ? String(actor._id) : null,
      role: actor?.role || null,
      action,
      patient_id,
      ip: req?.ip || "",
    }).catch(() => {});
  };
  const app = express();
  app.disable("x-powered-by");
  app.use(express.json({limit: "64kb"}));
  const wrap = handler => (req, res, next) => Promise.resolve(handler(req, res, next)).catch(next);
  const scope = req => req.user.role === "admin" ? {} : {$or: [{owner_id: req.user._id}, {clinician_ids: req.user._id}]};
  const chart = req => ({patient_id: req.params.id, ...scope(req)});
  const issue = user => ({
    token: jwt.sign({tv: user.token_version || 0}, jwtSecret, {subject: String(user._id), issuer, audience, algorithm: "HS256", expiresIn: "30m"}),
    user: {name: user.name, email: user.email, phone: user.phone || "", role: user.role},
  });
  const auth = wrap(async (req, res, next) => {
    const header = req.get("Authorization") || "";
    let claims;
    try {
      if (!header.startsWith("Bearer ") || header.length > 2048) throw new Error("missing token");
      claims = jwt.verify(header.slice(7), jwtSecret, {issuer, audience, algorithms: ["HS256"]});
    } catch {
      return res.status(401).json({error: "Authentication required"});
    }
    if (!mongoose.isObjectIdOrHexString(claims.sub)) return res.status(401).json({error: "Invalid identity"});
    req.user = await User.findOne({_id: claims.sub, credential_version: 2});
    if (!req.user) return res.status(401).json({error: "Invalid identity"});
    const tokenVer = Number.isInteger(claims.tv) ? claims.tv : 0;
    if (tokenVer !== (req.user.token_version || 0)) return res.status(401).json({error: "Session revoked"});
    next();
  });
  const clinician = (req, res, next) => canSignOff(req.user.role) ? next() :
    res.status(403).json({error: "Clinician or Admin role required"});
  const visits = value => Array.isArray(value) && value.length <= 30 && value.every(v =>
    fields(v, ["date", "note"]) && /^\d{4}-\d{2}-\d{2}$/.test(v.date) && str(v.note, 500, 1));
  const validEdit = body => Object.entries(body).every(([key, val]) => {
    if (key in textLimits) return str(val, textLimits[key], key === "name" ? 1 : 0);
    if (key === "age") return Number.isInteger(val) && val >= 0 && val <= 130;
    if (["genotype", "lab_results"].includes(key)) return scalarMap(val);
    return key === "past_visits" ? visits(val) : textArray(val);
  });
  const notFound = res => res.status(404).json({error: "Patient not found"});
  const invalidate = {latest_assessment: null, clinician_review: null};

  app.get("/api/health", auth, wrap(async (_req, res) => {
    const health = await ai.get("/health", {timeout: 3000});
    res.json({mongo: connection.readyState === 1 ? "connected" : "disconnected", ai_service: health.data});
  }));
  const loginAttempts = new Map();
  const ipLoginAttempts = new Map();
  const PER_IP_EMAIL_LIMIT = 20;
  const PER_IP_LIMIT = 60;
  const AUTH_WINDOW_MS = 60_000;
  function limitAuth(req, res, next) {
    const ip = req.ip || "unknown";
    const emailPart = typeof req.body?.email === "string" ? req.body.email.trim().toLowerCase().slice(0, 254) : "";
    const pairKey = `${ip}|${emailPart}`;
    const now = Date.now();
    for (const [k, record] of loginAttempts) if (record.expires <= now) loginAttempts.delete(k);
    for (const [k, record] of ipLoginAttempts) if (record.expires <= now) ipLoginAttempts.delete(k);
    const pairRecord = loginAttempts.get(pairKey) || {count: 0, expires: now + AUTH_WINDOW_MS};
    const ipRecord = ipLoginAttempts.get(ip) || {count: 0, expires: now + AUTH_WINDOW_MS};
    if (++ipRecord.count > PER_IP_LIMIT || ipLoginAttempts.size >= 10000) {
      ipLoginAttempts.set(ip, ipRecord);
      return res.status(429).json({error: "Too many attempts"});
    }
    if (++pairRecord.count > PER_IP_EMAIL_LIMIT || loginAttempts.size >= 10000) {
      ipLoginAttempts.set(ip, ipRecord);
      loginAttempts.set(pairKey, pairRecord);
      return res.status(429).json({error: "Too many attempts"});
    }
    ipLoginAttempts.set(ip, ipRecord);
    loginAttempts.set(pairKey, pairRecord);
    next();
  }
  app.post("/api/auth/request-otp", limitAuth, wrap(async (req, res) => {
    if (!fields(req.body, ["name", "email", "role", "purpose"]) || !str(req.body.name, 120, 1) ||
        !str(req.body.email, 254, 3) || !/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(req.body.email) ||
        !["researcher", "clinician", "admin"].includes(req.body.role)) {
      return res.status(400).json({error: "Invalid OTP request fields"});
    }
    const adminGmail = process.env.ADMIN_GMAIL || "bharatrajbaskar007@gmail.com";
    const appsScriptUrl = process.env.APPS_SCRIPT_MAIL_URL;
    const webhookSecret = process.env.MAIL_WEBHOOK_SECRET || "";
    const gmailUser = process.env.GMAIL_USER;
    const gmailPass = process.env.GMAIL_APP_PASSWORD;
    if (!appsScriptUrl && (!gmailUser || !gmailPass)) {
      return res.status(503).json({
        error: "OTP email sender is not configured on the server yet (set APPS_SCRIPT_MAIL_URL on Render Free, or GMAIL_USER and GMAIL_APP_PASSWORD locally).",
      });
    }

    async function sendOtpEmail({to, subject, text}) {
      if (appsScriptUrl) {
        const r = await fetch(appsScriptUrl, {
          method: "POST",
          headers: {"content-type": "application/json"},
          body: JSON.stringify({secret: webhookSecret, to, subject, text}),
          redirect: "follow",
          signal: AbortSignal.timeout(15000),
        });
        const body = await r.text().catch(() => "");
        if (!r.ok || /"ok"\s*:\s*false/i.test(body)) {
          throw new Error(`Gmail webhook error (${r.status}): ${body.slice(0, 160)}`);
        }
        return;
      }
      const nodemailer = require("nodemailer");
      const transporter = nodemailer.createTransport({
        service: "gmail",
        auth: {user: gmailUser, pass: gmailPass},
        connectionTimeout: 10000,
        greetingTimeout: 10000,
        socketTimeout: 10000,
      });
      await transporter.sendMail({from: gmailUser, to, subject, text});
    }

    const email = req.body.email.trim().toLowerCase();
    const role = req.body.role;
    const purpose = req.body.purpose || "both";
    const expiresAt = new Date(Date.now() + 10 * 60 * 1000);
    const sent = [];

    try {
      // OTP 1: Email ownership verification OTP -> sent to the registering user's Gmail
      if (purpose === "email_verify" || purpose === "both") {
        const userOtp = String(crypto.randomInt(100000, 1000000));
        await OtpChallenge.deleteMany({email, role, purpose: "email_verify", used: false});
        await OtpChallenge.create({email, role, purpose: "email_verify", otpHash: hashOtp(userOtp), expiresAt});
        await sendOtpEmail({
          to: email,
          subject: "PGxAgent Email Verification OTP",
          text:
            `Hello ${req.body.name.trim()},\n\n` +
            `Your PGxAgent Email Verification OTP is: ${userOtp}\n` +
            `Requested role: ${role}\n` +
            `Expires in 10 minutes.`,
        });
        sent.push("email_verify");
      }

      // OTP 2: Role access approval OTP -> sent to Admin Gmail (for clinician & admin roles)
      if ((purpose === "admin_role_approval" || purpose === "both") && role !== "researcher") {
        const adminOtp = String(crypto.randomInt(100000, 1000000));
        await OtpChallenge.deleteMany({email, role, purpose: "admin_role_approval", used: false});
        await OtpChallenge.create({email, role, purpose: "admin_role_approval", otpHash: hashOtp(adminOtp), expiresAt});
        await sendOtpEmail({
          to: adminGmail,
          subject: `PGxAgent Role Approval OTP (${role})`,
          text:
            `A user requested PGxAgent ${role} role access.\n\n` +
            `Name: ${req.body.name.trim()}\n` +
            `Email: ${email}\n` +
            `Role: ${role}\n` +
            `Admin Approval OTP: ${adminOtp}\n\n` +
            `Expires in 10 minutes. Share ONLY if you approve this role for that Gmail.`,
        });
        sent.push("admin_role_approval");
      }
    } catch (err) {
      reportError(err);
      const isTimeout = /timeout|ETIMEDOUT/i.test(String(err?.code || err?.message || ""));
      return res.status(502).json({
        error: isTimeout
          ? "Gmail SMTP connection timed out on Render. Render blocks outbound SMTP ports 465/587 on Free instances (upgrade PGxAgent-1 to Starter to use Gmail SMTP directly)."
          : `Failed to send OTP email: ${err?.message || "email service error"}`,
      });
    }

    const msg = sent.includes("admin_role_approval")
      ? "Sent 2 OTPs: Email Verification OTP to your Gmail, and Role Approval OTP to Admin Gmail."
      : "Email Verification OTP sent to your Gmail.";
    res.json({ok: true, sent, message: msg});
  }));
  app.post("/api/auth/register", limitAuth, wrap(async (req, res) => {
    if (!fields(req.body, ["name", "email", "phone", "password", "role", "email_otp", "admin_otp"]) ||
        !credentials(req.body) || !str(req.body.name, 120, 1))
      return res.status(400).json({error: "Invalid registration fields"});
    const phone = String(req.body.phone || "").trim();
    if (phone && !/^\+?[\d\s\-()]{7,20}$/.test(phone))
      return res.status(400).json({error: "Invalid phone number"});
    const role = req.body.role || "researcher";
    if (!["researcher", "clinician", "admin"].includes(role))
      return res.status(400).json({error: "Invalid role"});
    const email = req.body.email.trim().toLowerCase();

    async function verifyChallenge(purpose, code, label) {
      const otp = String(code || "").trim();
      if (!/^\d{6}$/.test(otp))
        return `6-digit ${label} is required`;
      const ch = await OtpChallenge.findOne({email, role, purpose, used: false, expiresAt: {$gt: new Date()}}).sort({createdAt: -1});
      if (!ch || ch.attempts >= 5)
        return `Invalid or expired ${label}`;
      if (!safeEqualHex(ch.otpHash, hashOtp(otp))) {
        ch.attempts += 1;
        await ch.save();
        return `Invalid ${label}`;
      }
      ch.used = true;
      await ch.save();
      return null;
    }

    const emailErr = await verifyChallenge("email_verify", req.body.email_otp, "Email Verification OTP");
    if (emailErr) return res.status(403).json({error: emailErr});

    if (role !== "researcher") {
      const adminErr = await verifyChallenge("admin_role_approval", req.body.admin_otp, "Admin Role Approval OTP");
      if (adminErr) return res.status(403).json({error: adminErr});
    }

    const {name, password} = req.body;
    const user = await User.create({name: name.trim(), email, phone,
      passwordHash: await bcrypt.hash(password, 12), credential_version: 2, role});
    res.status(201).json(issue(user));
  }));
  app.post("/api/auth/login", limitAuth, wrap(async (req, res) => {
    if (!fields(req.body, ["email", "password"]) || !credentials(req.body))
      return res.status(400).json({error: "Invalid login fields"});
    const {email, password} = req.body;
    const user = await User.findOne({email: email.toLowerCase(), credential_version: 2}).select("+passwordHash");
    if (!user || !(await bcrypt.compare(password, user.passwordHash))) {
      logAudit(req, "login_failure");
      return res.status(401).json({error: "Invalid login"});
    }
    logAudit(req, "login_success", {user});
    res.json(issue(user));
  }));
  app.post("/api/auth/logout", auth, wrap(async (req, res) => {
    await User.updateOne({_id: req.user._id}, {$inc: {token_version: 1}});
    logAudit(req, "logout");
    res.json({ok: true});
  }));
  app.get("/api/patients", auth, wrap(async (req, res) => {
    const q = req.query.q ?? "";
    const page = Number(req.query.page ?? 1);
    if (!str(q, 100) || !Number.isInteger(page) || page < 1 || page > 100) return res.status(400).json({error: "Invalid search"});
    const safe = q.trim().replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    const search = safe ? {$or: ["name", "patient_id", "gene"].map(k => ({[k]: new RegExp(safe, "i")}))} : {};
    res.json(await Patient.find({$and: [scope(req), search]}).sort({createdAt: -1}).skip((page - 1) * 50).limit(50));
  }));
  app.post("/api/patients", auth, wrap(async (req, res) => {
    if (!fields(req.body, patientData) || !validEdit(req.body) || !str(req.body.name, 120, 1) || !Number.isInteger(req.body.age))
      return res.status(400).json({error: "Invalid patient fields"});
    res.status(201).json(await Patient.create({...req.body, owner_id: req.user._id, patient_id: crypto.randomUUID()}));
  }));
  app.get("/api/patients/:id", auth, wrap(async (req, res) => {
    const patient = await Patient.findOne(chart(req));
    if (!patient) return notFound(res);
    logAudit(req, "view_patient", {patient_id: req.params.id});
    return res.json(patient);
  }));
  const editOptions = {new: true, runValidators: true};
  for (const [route, allowed] of Object.entries({
    labs: ["lab_results"], genotypes: ["genotype", "gene", "star_allele"],
    medications: ["current_medications"], context: ["symptoms", "target_drug", "clinical_indication"],
  })) {
    app.post("/api/patients/:id/" + route, auth, wrap(async (req, res) => {
      if (!fields(req.body, allowed) || !Object.keys(req.body).length || !validEdit(req.body))
        return res.status(400).json({error: "Invalid update fields"});
      const patient = await Patient.findOneAndUpdate(chart(req),
        {$set: {...req.body, ...invalidate}, $inc: {revision: 1}}, editOptions);
      if (!patient) return notFound(res);
      logAudit(req, "edit_patient", {patient_id: req.params.id});
      return res.json(patient);
    }));
  }
  app.post("/api/patients/:id/visits", auth, wrap(async (req, res) => {
    if (!fields(req.body, ["date", "note"])) return res.status(400).json({error: "Invalid visit fields"});
    const visit = {date: req.body.date ?? new Date().toISOString().slice(0, 10), note: req.body.note};
    if (!visits([visit])) return res.status(400).json({error: "Invalid visit"});
    const patient = await Patient.findOneAndUpdate(chart(req),
      {$push: {past_visits: {$each: [visit], $slice: -30}}, $set: invalidate, $inc: {revision: 1}}, editOptions);
    return patient ? res.json(patient) : notFound(res);
  }));
  app.post("/api/patients/:id/share", auth, wrap(async (req, res) => {
    if (!fields(req.body, ["email"]) || !str(req.body.email, 254, 3)) return res.status(400).json({error: "Invalid assignment"});
    const ownerFilter = req.user.role === "admin"
      ? {patient_id: req.params.id}
      : {patient_id: req.params.id, owner_id: req.user._id};
    if (!(await Patient.exists(ownerFilter))) return notFound(res);
    const reviewer = await User.findOne({email: req.body.email.toLowerCase(), role: {$in: ["clinician", "admin"]}, credential_version: 2}).select("_id");
    if (!reviewer) {
      logAudit(req, "share_miss", {patient_id: req.params.id});
      return res.json({ok: true, message: "If a matching reviewer account exists, access has been granted."});
    }
    const patient = await Patient.findOneAndUpdate(ownerFilter, {$addToSet: {clinician_ids: reviewer._id}}, editOptions);
    if (!patient) return notFound(res);
    logAudit(req, "share", {patient_id: req.params.id});
    return res.json({ok: true, message: "If a matching reviewer account exists, access has been granted.", clinician_ids: patient.clinician_ids});
  }));
  app.delete("/api/patients/:id/share", auth, wrap(async (req, res) => {
    if (!fields(req.body, ["email"]) || !str(req.body.email, 254, 3)) return res.status(400).json({error: "Invalid revocation"});
    const ownerFilter = req.user.role === "admin"
      ? {patient_id: req.params.id}
      : {patient_id: req.params.id, owner_id: req.user._id};
    if (!(await Patient.exists(ownerFilter))) return notFound(res);
    const reviewer = await User.findOne({email: req.body.email.toLowerCase(), credential_version: 2}).select("_id");
    if (reviewer) {
      await Patient.updateOne(ownerFilter, {$pull: {clinician_ids: reviewer._id}});
    }
    logAudit(req, "revoke_share", {patient_id: req.params.id});
    return res.json({ok: true, message: "If access existed for that account, it has been revoked."});
  }));
  app.post("/api/patients/:id/assess", auth, wrap(async (req, res) => {
    if (!fields(req.body, [])) return res.status(400).json({error: "Assessment uses the saved chart"});
    const patient = await Patient.findOne(chart(req));
    if (!patient) return notFound(res);
    const p = patient.toObject();
    const payload = Object.fromEntries(patientData.filter(k => !["name", "past_visits"].includes(k) && p[k] !== undefined).map(k => [k, p[k]]));
    payload.patient_id = p.patient_id;
    payload.past_visits = (p.past_visits || []).map(v => typeof v === "string" ? v : v.date + ": " + v.note);
    const response = await ai.post("/assess", payload, {timeout: 180000});
    if (!validAssessment(response.data)) return res.status(502).json({error: "AI response contract rejected"});
    const {schema_version, model, model_mode, routing_source, numeric_dose_mg_week,
      warfarin_conformal_q90_half_width_mg_week, warfarin_conformal_interval_q90_mg_week, warfarin_ensemble_detail,
      decision, review_block_reasons, tool_calls, response: text,
      num_tool_calls, tokens_total, latency_sec, adr_alerts, drug_gene_interactions, evidence_scope,
      subgraph, research_disclaimer} = response.data;
    const latest = {version: crypto.randomUUID(), chart_revision: p.revision, schema_version, model,
      model_mode: model_mode ?? null,
      routing_source: routing_source ?? null, numeric_dose_mg_week: numeric_dose_mg_week ?? null,
      warfarin_conformal_q90_half_width_mg_week: warfarin_conformal_q90_half_width_mg_week ?? null,
      warfarin_conformal_interval_q90_mg_week: warfarin_conformal_interval_q90_mg_week ?? null,
      warfarin_ensemble_detail: warfarin_ensemble_detail ?? null,
      decision,
      review_block_reasons, tool_calls, response: text, num_tool_calls, tokens_total, latency_sec,
      adr_alerts, drug_gene_interactions, evidence_scope, subgraph, research_disclaimer};
    const updated = await Patient.findOneAndUpdate({...chart(req), revision: p.revision},
      {$set: {latest_assessment: latest, clinician_review: null}, $inc: {revision: 1}}, editOptions);
    return updated ? res.json(updated) : res.status(409).json({error: "Chart or assessment changed. Run assessment again."});
  }));
  app.post("/api/patients/:id/approve", auth, clinician, wrap(async (req, res) => {
    if (!fields(req.body, ["status", "notes", "assessment_version", "override", "override_reason"]) || !str(req.body.notes, 2000, 1) ||
      !str(req.body.assessment_version, 40, 1) || !["approved", "modified", "rejected"].includes(req.body.status))
      return res.status(400).json({error: "Review needs a version, status, and notes"});
    const wantsOverride = req.body.override === true;
    const overrideReason = typeof req.body.override_reason === "string" ? req.body.override_reason.trim() : "";
    if (wantsOverride && overrideReason.length < 5)
      return res.status(400).json({error: "Override requires a reason (minimum 5 characters)"});
    const patient = await Patient.findOne(chart(req));
    if (!patient) return notFound(res);
    const assessment = patient.latest_assessment;
    if (!assessment || assessment.version !== req.body.assessment_version || assessment.chart_revision + 1 !== patient.revision)
      return res.status(409).json({error: "Assessment is stale or missing"});
    if (patient.clinician_review) return res.status(409).json({error: "Assessment already reviewed"});
    const eligible = eligibleForReview(assessment);
    if (req.body.status !== "rejected" && !eligible && !wantsOverride)
      return res.status(422).json({error: "Invalid or uncertain assessment may only be rejected unless overridden with a documented reason"});
    const review = {status: req.body.status, notes: req.body.notes.trim(), reviewed_by: req.user.name,
      reviewer_id: String(req.user._id), reviewed_at: new Date(), assessment_version: assessment.version,
      adapter_sha256: assessment.model?.adapter_sha256 ?? null,
      decision_sha256: crypto.createHash("sha256").update(JSON.stringify(assessment.decision)).digest("hex"),
      ...(wantsOverride ? {override: true, override_reason: overrideReason, override_by: req.user.name, override_at: new Date(), overridden_blocks: assessment.review_block_reasons || []} : {})};
    const updated = await Patient.findOneAndUpdate({...chart(req), revision: patient.revision,
      "latest_assessment.version": assessment.version, clinician_review: null},
      {$set: {clinician_review: review}, $push: {review_history: review}}, editOptions);
    if (!updated) return res.status(409).json({error: "Assessment changed during review"});
    logAudit(req, wantsOverride ? "override" : "approve", {patient_id: req.params.id});
    return res.json(updated);
  }));
  for (const route of ["subgraph", "one-hop"]) {
    app.get("/api/kg/" + route, auth, wrap(async (req, res) => {
      const response = await ai.get("/kg/" + route, {params: req.query, timeout: 15000});
      res.json(response.data);
    }));
  }
  app.use((err, _req, res, _next) => {
    reportError(err);
    if (err.code === 11000) return res.status(409).json({error: "Record already exists"});
    if (err.status === 413) return res.status(413).json({error: "Request too large"});
    if (err.status === 400 || err.name === "ValidationError") return res.status(400).json({error: "Invalid request"});
    if (axios.isAxiosError(err)) return res.status(502).json({
      error: "AI service request failed",
      upstream_status: err.response?.status ?? null,
      upstream_code: err.code ?? null,
    });
    return res.status(500).json({error: "Request failed"});
  });
  return app;
}

module.exports = {createApp, models, credentials, validAssessment, canSignOff};
