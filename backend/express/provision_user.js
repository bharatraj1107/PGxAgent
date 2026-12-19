"use strict";

const mongoose = require("mongoose");
const bcrypt = require("bcryptjs");
const {credentials, models} = require("./app");

async function main() {
  const {PGX_PROVISION_NAME: name, PGX_PROVISION_EMAIL: email, PGX_PROVISION_PASSWORD: password,
    PGX_PROVISION_ROLE: role, MONGO_URI} = process.env;
  if (!MONGO_URI || !["clinician", "admin"].includes(role) || !name?.trim() || name.length > 120 ||
      !credentials({email, password})) throw new Error("Supply MONGO_URI and valid PGX_PROVISION_* environment variables");
  const connection = await mongoose.createConnection(MONGO_URI).asPromise();
  try {
    const {User} = models(connection);
    await User.init();
    // Unique email constraint intentionally prevents upgrading an existing, unverified account.
    await User.create({name: name.trim(), email: email.toLowerCase(), role, credential_version: 2,
      passwordHash: await bcrypt.hash(password, 12)});
    console.log("Account provisioned");
  } finally {
    await connection.close();
  }
}

main().catch(() => {
  console.error("Provisioning failed. Verify configuration and use an email absent from the database.");
  process.exitCode = 1;
});
