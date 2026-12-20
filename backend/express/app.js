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
    passwordHash: {type: String, required: true, select: false},
    credential_version: Number,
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
    purpose: {type: String, enum: ["email_verify", "admin_approval"], required: true},
    role: {type: String, enum: ["researcher", "clinician", "admin"], required: true},
    otpHash: {type: String, required: true},
    attempts: {type: Number, default: 0},
    used: {type: Boolean, default: false},
    expiresAt: {type: Date, required: true, index: {expires: 0}},
  }, {timestamps: true, strict: "throw"});
  return {
    User: connection.models.User || connection.model("User", userSchema),
    Patient: connection.models.Patient || connection.model("Patient", patientSchema),
    OtpChallenge: connection.models.OtpChallenge || connection.model("OtpChallenge", otpSchema),
  };
}

function validAssessment(value) {
  return object(value) && value.schema_version === schemaVersion && object(value.model) &&
    value.model.base_model === reference.base_model && value.model.checkpoint === reference.checkpoint &&
    value.model.adapter_sha256 === reference.adapter_sha256 &&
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
  const {User, Patient, OtpChallenge} = models(connection);
  const hashOtp = code => crypto.createHash("sha256").update(String(code)).digest("hex");
  const app = express();
  app.disable("x-powered-by");
  app.use(express.json({limit: "64kb"}));
  const wrap = handler => (req, res, next) => Promise.resolve(handler(req, res, next)).catch(next);
  const scope = req => ({$or: [{owner_id: req.user._id}, {clinician_ids: req.user._id}]});
  const chart = req => ({patient_id: req.params.id, ...scope(req)});
  const issue = user => ({
    token: jwt.sign({}, jwtSecret, {subject: String(user._id), issuer, audience, algorithm: "HS256", expiresIn: "2h"}),
    user: {name: user.name, email: user.email, role: user.role},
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
    next();
  });
  const clinician = (req, res, next) => req.user.role === "clinician" ? next() :
    res.status(403).json({error: "Clinician role required"});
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
  const sendGmailOtp = async ({to, subject, text}) => {
    const gmailUser = process.env.GMAIL_USER;
    const gmailPass = process.env.GMAIL_APP_PASSWORD;
    if (!gmailUser || !gmailPass) {
      return {ok: false, error: "Gmail SMTP is not configured on the server yet (set GMAIL_USER and GMAIL_APP_PASSWORD on Render)."};
    }
    const nodemailer = require("nodemailer");
    const transporter = nodemailer.createTransport({
      service: "gmail",
      auth: {user: gmailUser, pass: gmailPass},
    });
    await transporter.sendMail({from: gmailUser, to, subject, text});
    return {ok: true};
  };
  const verifyOtpChallenge = async ({email, purpose, role, code}) => {
    const otp = String(code || "").trim();
    if (!/^\d{6}$/.test(otp)) return {ok: false, status: 400, error: "Valid 6-digit OTP is required for " + purpose};
    const challenge = await OtpChallenge.findOne({email, purpose, role, used: false, expiresAt: {$gt: new Date()}}).sort({createdAt: -1});
    if (!challenge || challenge.attempts >= 5) return {ok: false, status: 403, error: "Invalid or expired OTP (" + purpose + ")"};
    if (challenge.otpHash !== hashOtp(otp)) {
      challenge.attempts += 1;
      await challenge.save();
      return {ok: false, status: 403, error: "Invalid OTP (" + purpose + ")"};
    }
    challenge.used = true;
    await challenge.save();
    return {ok: true};
  };
  app.post("/api/auth/request-email-otp", limitAuth, wrap(async (req, res) => {
    if (!fields(req.body, ["name", "email", "role"]) || !str(req.body.name, 120, 1) ||
        !str(req.body.email, 254, 3) || !/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(req.body.email) ||
        !["researcher", "clinician", "admin"].includes(req.body.role)) {
      return res.status(400).json({error: "Invalid email OTP request fields"});
    }
    const email = req.body.email.trim().toLowerCase();
    const role = req.body.role;
    const otp = String(crypto.randomInt(100000, 1000000));
    const expiresAt = new Date(Date.now() + 10 * 60 * 1000);
    await OtpChallenge.deleteMany({email, purpose: "email_verify", role, used: false});
    await OtpChallenge.create({email, purpose: "email_verify", role, otpHash: hashOtp(otp), expiresAt});
    const sent = await sendGmailOtp({
      to: email,
      subject: "PGxAgent Email Verification OTP",
      text: `Hello ${req.body.name.trim()},\n\nYour PGxAgent email verification OTP is: ${otp}\n\nThis code expires in 10 minutes.`,
    });
    if (!sent.ok) return res.status(503).json({error: sent.error});
    res.json({ok: true, message: "Verification OTP sent to your email."});
  }));
  app.post("/api/auth/request-otp", limitAuth, wrap(async (req, res) => {
    if (!fields(req.body, ["name", "email", "role"]) || !str(req.body.name, 120, 1) ||
        !str(req.body.email, 254, 3) || !/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(req.body.email) ||
        !["clinician", "admin"].includes(req.body.role)) {
      return res.status(400).json({error: "Invalid OTP request fields"});
    }
    const adminGmail = process.env.ADMIN_GMAIL;
    if (!adminGmail) {
      return res.status(503).json({
        error: "Admin Gmail is not configured on the server yet (set ADMIN_GMAIL, GMAIL_USER, and GMAIL_APP_PASSWORD on Render).",
      });
    }
    const email = req.body.email.trim().toLowerCase();
    const role = req.body.role;
    const otp = String(crypto.randomInt(100000, 1000000));
    const expiresAt = new Date(Date.now() + 10 * 60 * 1000);
    await OtpChallenge.deleteMany({email, purpose: "admin_approval", role, used: false});
    await OtpChallenge.create({email, purpose: "admin_approval", role, otpHash: hashOtp(otp), expiresAt});
    const sent = await sendGmailOtp({
      to: adminGmail,
      subject: `PGxAgent Approval OTP for ${role} registration`,
      text:
        `A user requested PGxAgent ${role} access.\n\n` +
        `Name: ${req.body.name.trim()}\n` +
        `Email: ${email}\n` +
        `Role: ${role}\n` +
        `Approval OTP: ${otp}\n\n` +
        `This code expires in 10 minutes. Share it only if you approve this registration.`,
    });
    if (!sent.ok) return res.status(503).json({error: sent.error});
    res.json({ok: true, message: "Approval OTP sent to Admin Gmail. Enter the 6-digit OTP to finish registration."});
  }));
  app.post("/api/auth/register", limitAuth, wrap(async (req, res) => {
    if (!fields(req.body, ["name", "email", "password", "role", "emailOtp", "otp"]) ||
        !credentials(req.body) || !str(req.body.name, 120, 1))
      return res.status(400).json({error: "Invalid registration fields"});
    const role = req.body.role || "researcher";
    if (!["researcher", "clinician", "admin"].includes(role))
      return res.status(400).json({error: "Invalid role"});
    const email = req.body.email.trim().toLowerCase();
    // OTP 1: verify user's own email for ALL roles
    const emailCheck = await verifyOtpChallenge({email, purpose: "email_verify", role, code: req.body.emailOtp});
    if (!emailCheck.ok) return res.status(emailCheck.status).json({error: emailCheck.error});
    // OTP 2: verify Admin Gmail approval OTP for clinician / admin
    if (role !== "researcher") {
      const adminCheck = await verifyOtpChallenge({email, purpose: "admin_approval", role, code: req.body.otp});
      if (!adminCheck.ok) return res.status(adminCheck.status).json({error: adminCheck.error});
    }
    const {name, password} = req.body;
    const user = await User.create({name: name.trim(), email,
      passwordHash: await bcrypt.hash(password, 12), credential_version: 2, role});
    res.status(201).json(issue(user));
  }));
  app.post("/api/auth/login", limitAuth, wrap(async (req, res) => {
    if (!fields(req.body, ["email", "password"]) || !credentials(req.body))
      return res.status(400).json({error: "Invalid login fields"});
    const {email, password} = req.body;
    const user = await User.findOne({email: email.toLowerCase(), credential_version: 2}).select("+passwordHash");
    if (!user || !(await bcrypt.compare(password, user.passwordHash))) return res.status(401).json({error: "Invalid login"});
    res.json(issue(user));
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
    return patient ? res.json(patient) : notFound(res);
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
      return patient ? res.json(patient) : notFound(res);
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
    const ownerFilter = {patient_id: req.params.id, owner_id: req.user._id};
    if (!(await Patient.exists(ownerFilter))) return notFound(res);
    const reviewer = await User.findOne({email: req.body.email.toLowerCase(), role: "clinician", credential_version: 2}).select("_id");
    if (!reviewer) return res.status(404).json({error: "Clinician unavailable"});
    const patient = await Patient.findOneAndUpdate(ownerFilter, {$addToSet: {clinician_ids: reviewer._id}}, editOptions);
    return patient ? res.json(patient) : notFound(res);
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
    const {schema_version, model, routing_source, numeric_dose_mg_week, decision, review_block_reasons, tool_calls, response: text,
      num_tool_calls, tokens_total, latency_sec, adr_alerts, drug_gene_interactions, evidence_scope,
      subgraph, research_disclaimer} = response.data;
    const latest = {version: crypto.randomUUID(), chart_revision: p.revision, schema_version, model,
      routing_source: routing_source ?? null, numeric_dose_mg_week: numeric_dose_mg_week ?? null, decision,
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
      adapter_sha256: assessment.model.adapter_sha256,
      decision_sha256: crypto.createHash("sha256").update(JSON.stringify(assessment.decision)).digest("hex"),
      ...(wantsOverride ? {override: true, override_reason: overrideReason, override_by: req.user.name, override_at: new Date(), overridden_blocks: assessment.review_block_reasons || []} : {})};
    const updated = await Patient.findOneAndUpdate({...chart(req), revision: patient.revision,
      "latest_assessment.version": assessment.version, clinician_review: null},
      {$set: {clinician_review: review}, $push: {review_history: review}}, editOptions);
    return updated ? res.json(updated) : res.status(409).json({error: "Assessment changed during review"});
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
    if (axios.isAxiosError(err)) return res.status(502).json({error: "AI service request failed"});
    return res.status(500).json({error: "Request failed"});
  });
  return app;
}

module.exports = {createApp, models, credentials, validAssessment};
