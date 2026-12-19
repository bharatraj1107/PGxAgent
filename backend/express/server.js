"use strict";

const mongoose = require("mongoose");
const axios = require("axios");
const {models} = require("./app");
const {createHardenedApp} = require("./hardened_app");

async function main() {
  const JWT_SECRET = process.env.JWT_SECRET;
  const PGX_SERVICE_TOKEN = process.env.PGX_SERVICE_TOKEN;
  const MONGO_URI = process.env.MONGO_URI || process.env.MONGODB_URI;
  const FASTAPI_URL = process.env.FASTAPI_URL || process.env.PGX_FASTAPI_URL || "http://127.0.0.1:8001";
  if (!JWT_SECRET || Buffer.byteLength(JWT_SECRET) < 32 || !PGX_SERVICE_TOKEN ||
      PGX_SERVICE_TOKEN.length < 32 || JWT_SECRET === PGX_SERVICE_TOKEN || !MONGO_URI)
    throw new Error("Configure MONGO_URI (or MONGODB_URI) and separate JWT_SECRET and PGX_SERVICE_TOKEN values");
  const connection = await mongoose.createConnection(MONGO_URI).asPromise();
  try {
    const {User, Patient} = models(connection);
    await Promise.all([User.init(), Patient.init()]);
    const ai = axios.create({baseURL: FASTAPI_URL,
      headers: {"X-PGX-Service-Token": PGX_SERVICE_TOKEN}, maxContentLength: 2 * 1024 * 1024,
      maxRedirects: 0, proxy: false});
    const app = createHardenedApp({connection, jwtSecret: JWT_SECRET, ai});
    const port = Number(process.env.PORT || "4000");
    const host = process.env.HOST || "0.0.0.0";
    app.listen(port, host, () => console.log("PGx API listening on " + host + ":" + port));
  } catch (err) {
    await connection.close();
    throw err;
  }
}

main().catch(() => {
  console.error("PGx API could not start. Check service credentials, port, and MongoDB configuration.");
  process.exitCode = 1;
});
