// The real login for the reader's tests (spike/worker/tests/test_login.py): the same settings and routes,
// on SQLite with the tables from migrations/, reached over plain HTTP instead of a binding. Google,
// GitHub and Turnstile are played here. Prints its port when it is ready, and gives the emails it would have sent at /test/mails.
import { readdirSync, readFileSync } from "node:fs";
import { createServer } from "node:http";
import { DatabaseSync } from "node:sqlite";
import { login } from "../src/auth.js";
import { handler } from "../src/index.js";

const env = {
  BASE_URL: "https://reader.example", APP_NAME: "Reader", MAIL_FROM: "login@reader.example", LIMITS: '{"mailsPerHour": 5, "mailsPerDay": 100, "guessesPerHour": 10}', AUTH_SECRET: "a secret that only these tests use, 9f2c71",
  GOOGLE_CLIENT_ID: "g", GOOGLE_CLIENT_SECRET: "g", GITHUB_CLIENT_ID: "h", GITHUB_CLIENT_SECRET: "h",
  ...(process.argv.includes("--no-bot-check") ? {} : { TURNSTILE_SITE_KEY: "site-key", TURNSTILE_SECRET_KEY: "t" }),
};
const db = new DatabaseSync(":memory:");
env.DB = { prepare: (sql) => ({ bind: (...params) => ({ run: async () => db.prepare(sql).run(...params) }) }) }; // as D1 has it
const migrations = new URL("../migrations/", import.meta.url);
for (const name of readdirSync(migrations).sort()) db.exec(readFileSync(new URL(name, migrations), "utf8"));

// A provider's code is the profile itself, as JSON: {id, email, verified}.
const encoded = (value) => Buffer.from(JSON.stringify(value)).toString("base64url");
globalThis.fetch = async (url, options) => {
  const { host, pathname } = new URL(url.url ?? url);
  const body = String(options?.body ?? "");
  if (host === "oauth2.googleapis.com") {
    const { id, email, verified } = JSON.parse(new URLSearchParams(body).get("code"));
    const now = Math.floor(Date.now() / 1000);
    const claims = { iss: "https://accounts.google.com", aud: "g", sub: id, email, email_verified: verified, name: id, iat: now, exp: now + 3600 };
    return Response.json({ access_token: "t", expires_in: 3600, token_type: "Bearer", id_token: `${encoded({ alg: "RS256" })}.${encoded(claims)}.x` });
  }
  if (host === "github.com") {
    const code = body.startsWith("{") ? JSON.parse(body).code : new URLSearchParams(body).get("code");
    return Response.json({ access_token: encoded(JSON.parse(code)), token_type: "bearer" });
  }
  if (host === "api.github.com") {
    const token = new Headers(options.headers).get("authorization").split(" ")[1];
    const { id, email, verified } = JSON.parse(Buffer.from(token, "base64url"));
    return Response.json(pathname === "/user/emails" ? [{ email, primary: true, verified }] : { id, login: id, name: id, email });
  }
  if (host === "challenges.cloudflare.com") {
    const { secret, response, remoteip } = JSON.parse(body);
    if (response === "outage") return new Response(null, { status: 500 });
    return Response.json({ success: secret === "t" && ["a-person", "elsewhere", "another-form"].includes(response) && !remoteip, "error-codes": [],
      hostname: response === "elsewhere" ? "other.example" : "reader.example", action: response === "another-form" ? "other" : "email" });
  }
  throw new Error(`the tests don't go to ${host}`);
};

const mails = [];
const answer = handler(login(env, db, async (mail) => void mails.push(mail)), env);

createServer(async (req, res) => {
  const chunks = [];
  for await (const chunk of req) chunks.push(chunk);
  if (req.url === "/test/mails") return res.end(JSON.stringify(mails));
  if (req.url === "/test/an-hour-later") {
    for (const { id, since } of db.prepare("SELECT id, since FROM login_guess").all())
      db.prepare("UPDATE login_guess SET since = ? WHERE id = ?").run(new Date(new Date(since) - 60 * 60 * 1000 - 1).toISOString(), id);
    return res.end();
  }
  // For tests of what is cleared up: rows as they are, or changed first.
  if (req.url === "/test/sql") {
    const { sql, params } = JSON.parse(Buffer.concat(chunks));
    return res.end(JSON.stringify(db.prepare(sql).all(...params)));
  }
  const got = await answer(new Request(env.BASE_URL + req.url, { method: req.method, headers: req.headers, body: chunks.length ? Buffer.concat(chunks) : undefined }));
  res.writeHead(got.status, [...got.headers].filter(([k]) => k !== "set-cookie").concat(got.headers.getSetCookie().map((c) => ["set-cookie", c])).flat());
  res.end(Buffer.from(await got.arrayBuffer()));
}).listen(0, "127.0.0.1", function () {
  console.log(this.address().port);
});
