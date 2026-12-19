"use strict";

const mongoose = require("mongoose");
const axios = require("axios");
const {models} = require("./app");
const {createHardenedApp} = require("./hardened_app");

async function main() {
  const {JWT_SECRET, PGX_SERVICE_TOKEN, MONGO_URI} = process.env;
  if (!JWT_SECRET || Buffer.byteLength(JWT_SECRET) < 32 || !PGX_SERVICE_TOKEN ||
      PGX_SERVICE_TOKEN.length < 32 || JWT_SECRET === PGX_SERVICE_TOKEN || !MONGO_URI)
    throw new Error("Configure MONGO_URI and separate JWT_SECRET and PGX_SERVICE_TOKEN values");
  const connection = await mongoose.createConnection(MONGO_URI).asPromise();
  try {
    const {User, Patient} = models(connection);
    await Promise.all([User.init(), Patient.init()]);
    const ai = axios.create({baseURL: process.env.FASTAPI_URL || "http://127.0.0.1:8001",
      headers: {"X-PGX-Service-Token": PGX_SERVICE_TOKEN}, maxContentLength: 2 * 1024 * 1024,
      maxRedirects: 0, proxy: false});
    const app = createHardenedApp({connection, jwtSecret: JWT_SECRET, ai});
    const port = Number(process.env.PORT || "4000");
    app.listen(port, "127.0.0.1", () => console.log("PGx API listening on loopback port " + port));
  } catch (err) {
    await connection.close();
    throw err;
  }
}

main().catch(() => {
  console.error("PGx API could not start. Check service credentials, port, and MongoDB configuration.");
  process.exitCode = 1;
});
