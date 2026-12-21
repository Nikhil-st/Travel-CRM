#!/usr/bin/env node
/* n8n bootstrap for TripDesk CRM.
 *
 *   node bootstrap.js plan    → decides what the entrypoint must import (prints shell variables)
 *   node bootstrap.js mark    → records that the current workflow bundle is installed
 *   node bootstrap.js owner   → waits for n8n, then creates the owner account once (background)
 *
 * Rules: workflows and the webhook-auth credential are (re)installed only when the bundle or the
 * automation key changes; WhatsApp / Gmail credentials are created once as placeholders and never
 * overwritten, so values entered in the n8n UI survive restarts and redeploys.
 */
"use strict";
const fs = require("fs");
const path = require("path");
const crypto = require("crypto");
const http = require("http");

const WF_DIR = process.env.TD_WORKFLOWS_DIR || "/td/workflows";
const CRED_FILE = process.env.TD_CREDENTIALS_FILE || "/td/credentials.json";
const OUT_DIR = process.env.TD_TMP || "/tmp/td";
const HOOK_CRED_ID = "tdCrmWebhookAuth";

function pg() {
  const candidates = [process.env.N8N_MODULES, "/usr/local/lib/node_modules/n8n/node_modules", "/usr/local/lib/node_modules/n8n",
    path.join(process.cwd(), "node_modules")]
    .filter(Boolean);
  for (const base of candidates) {
    try { return require(require.resolve("pg", { paths: [base] })); } catch { /* next */ }
  }
  throw new Error("pg module not found");
}

async function db() {
  const { Client } = pg();
  const ssl = process.env.DB_POSTGRESDB_SSL_ENABLED === "true" ? { rejectUnauthorized: false } : undefined;
  const c = new Client({
    host: process.env.DB_POSTGRESDB_HOST, port: +(process.env.DB_POSTGRESDB_PORT || 5432),
    database: process.env.DB_POSTGRESDB_DATABASE, user: process.env.DB_POSTGRESDB_USER,
    password: process.env.DB_POSTGRESDB_PASSWORD, ssl,
  });
  await c.connect();
  const schema = process.env.DB_POSTGRESDB_SCHEMA || "public";
  if (!/^[a-z_][a-z0-9_]*$/.test(schema)) throw new Error("bad schema");
  await c.query(`CREATE SCHEMA IF NOT EXISTS ${schema}`);
  await c.query(`CREATE TABLE IF NOT EXISTS ${schema}.td_bootstrap (key text PRIMARY KEY, value text NOT NULL, updated_at timestamptz DEFAULT now())`);
  return { c, schema };
}

function bundleHash() {
  const h = crypto.createHash("sha256");
  for (const f of fs.readdirSync(WF_DIR).filter((x) => x.endsWith(".json")).sort()) h.update(f).update(fs.readFileSync(path.join(WF_DIR, f)));
  h.update(process.env.AUTOMATION_KEY || "").update(process.env.INBOUND_GMAIL || "");
  return h.digest("hex");
}

async function plan() {
  fs.mkdirSync(OUT_DIR, { recursive: true });
  let conn;
  try { conn = await db(); } catch (e) {
    console.error(`[bootstrap] state check unavailable (${e.message}); installing workflows and webhook key only`);
    const creds = JSON.parse(fs.readFileSync(CRED_FILE, "utf8")).filter((cr) => cr.id === HOOK_CRED_ID)
      .map((cr) => ({ ...cr, data: { name: "X-Automation-Key", value: process.env.AUTOMATION_KEY } }));
    fs.writeFileSync(path.join(OUT_DIR, "credentials.json"), JSON.stringify(creds));
    console.log("TD_IMPORT_WORKFLOWS=1\nTD_IMPORT_CREDENTIALS=1\nTD_BUNDLE=unknown");
    return;
  }
  const { c, schema } = conn;
  const want = bundleHash();
  let have = null, existing = new Set();
  try {
    have = (await c.query(`SELECT value FROM ${schema}.td_bootstrap WHERE key='bundle'`)).rows[0]?.value || null;
    const r = await c.query(`SELECT id FROM ${schema}.credentials_entity`);
    existing = new Set(r.rows.map((x) => x.id));
  } catch { /* first boot: n8n tables don't exist yet */ }
  await c.end();
  const creds = JSON.parse(fs.readFileSync(CRED_FILE, "utf8"));
  const toImport = creds.filter((cr) => cr.id === HOOK_CRED_ID ? have !== want : !existing.has(cr.id)).map((cr) =>
    cr.id === HOOK_CRED_ID ? { ...cr, data: { name: "X-Automation-Key", value: process.env.AUTOMATION_KEY } } : cr);
  if (toImport.length) fs.writeFileSync(path.join(OUT_DIR, "credentials.json"), JSON.stringify(toImport));
  console.log(`TD_IMPORT_WORKFLOWS=${have === want ? 0 : 1}`);
  console.log(`TD_IMPORT_CREDENTIALS=${toImport.length ? 1 : 0}`);
  console.log(`TD_BUNDLE=${want}`);
}

async function mark() {
  let conn;
  try { conn = await db(); } catch (e) { return console.error(`[bootstrap] could not record bundle: ${e.message}`); }
  const { c, schema } = conn;
  await c.query(`INSERT INTO ${schema}.td_bootstrap (key, value) VALUES ('bundle', $1)
                 ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value, updated_at=now()`, [bundleHash()]);
  await c.end();
}

function request(method, url, body) {
  return new Promise((resolve) => {
    const data = body ? JSON.stringify(body) : null;
    const req = http.request(url, { method, headers: data ? { "Content-Type": "application/json", "Content-Length": Buffer.byteLength(data) } : {} }, (res) => {
      let buf = ""; res.on("data", (d) => (buf += d)); res.on("end", () => resolve({ status: res.statusCode, body: buf }));
    });
    req.on("error", () => resolve({ status: 0, body: "" }));
    req.setTimeout(10000, () => { req.destroy(); resolve({ status: 0, body: "" }); });
    if (data) req.write(data);
    req.end();
  });
}

async function owner() {
  const email = process.env.N8N_OWNER_EMAIL, password = process.env.N8N_OWNER_PASSWORD;
  if (!email || !password) return console.log("[bootstrap] N8N_OWNER_EMAIL/PASSWORD not set; owner setup left to the UI");
  const base = `http://127.0.0.1:${process.env.N8N_PORT || 5678}`;
  for (let i = 0; i < 180; i++) {
    const h = await request("GET", `${base}/healthz`);
    if (h.status === 200) break;
    await new Promise((r) => setTimeout(r, 2000));
  }
  // /healthz answers before the REST routes are registered: retry 404s for a while
  for (let i = 0; i < 40; i++) {
    const r = await request("POST", `${base}/rest/owner/setup`, { email, password, firstName: "TripDesk", lastName: "Admin" });
    if (r.status === 200) return console.log("[bootstrap] owner account created");
    if (r.status === 400 || r.status === 403) return console.log("[bootstrap] owner already configured");
    await new Promise((res) => setTimeout(res, 3000));
  }
  console.log("[bootstrap] owner setup gave up; finish it in the n8n UI");
}

const cmd = process.argv[2];
({ plan, mark, owner }[cmd] || (async () => { console.error("usage: bootstrap.js plan|mark|owner"); process.exit(2); }))()
  .catch((e) => { console.error("[bootstrap]", e.message); process.exit(1); });
