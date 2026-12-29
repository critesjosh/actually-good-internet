// How people and their agents sign in. Better Auth does the work; this is only its settings.
import { createHmac } from "node:crypto";
import { getCurrentAdapter } from "@better-auth/core/context";
import { mcp } from "@better-auth/mcp";
import { betterAuth } from "better-auth";
import { APIError, createAuthMiddleware } from "better-auth/api";
import { captcha, jwt } from "better-auth/plugins";
import { newMail, resetMail } from "./mail.js";

const is = (field, value) => ({ field, value });
const IP_HEADER = "x-reader-ip"; // from the reader, which sets it on every request

// The database is the reader's too, so the names say whose tables these are.
const table = (name) => ({ modelName: `login_${name}` });
const oauthTables = {
  oauthClient: table("oauth_client"),
  oauthResource: table("oauth_resource"),
  oauthClientResource: table("oauth_client_resource"),
  oauthRefreshToken: table("oauth_refresh_token"),
  oauthAccessToken: table("oauth_access_token"),
  oauthConsent: table("oauth_consent"),
  oauthClientAssertion: table("oauth_client_assertion"),
};

/** The providers that have both of their values set, by their name in the settings. */
export function providers(env) {
  const out = {};
  for (const name of ["google", "github"]) {
    const key = name.toUpperCase();
    const clientId = env[`${key}_CLIENT_ID`], clientSecret = env[`${key}_CLIENT_SECRET`];
    if (clientId && clientSecret) out[name] = { clientId, clientSecret };
  }
  return out;
}

/** How many emails went to someone in the last hour. A table of its own, since Better Auth clears its rate limits sooner. */
const mailCount = {
  id: "mail-count",
  schema: {
    mailCount: {
      modelName: "login_mail_count",
      fields: {
        userId: { type: "string", required: true, unique: true, references: { model: "login_user", field: "id", onDelete: "cascade" } },
        count: { type: "number", required: true },
        since: { type: "date", required: true },
      },
    },
  },
};

const BOT_CHECK_ACTION = "email"; // what the check is for, also in the pages (login_pages.py)

/** The bot check (Cloudflare Turnstile), if both of its values are set. The site key goes into the pages. */
export const botCheck = ({ TURNSTILE_SITE_KEY: siteKey, TURNSTILE_SECRET_KEY: secretKey }) => (siteKey && secretKey ? { siteKey, secretKey } : null);

/**
 * The plugin tells Turnstile the visitor's address, which is optional, and only the network's for IPv6.
 * That might not match the one Turnstile saw, so it gets none. An answer counts only if it was given on this site, to one of these forms.
 */
function captchaWithoutAddress({ secretKey }, site) {
  const plugin = captcha({ provider: "cloudflare-turnstile", secretKey, expectedAction: BOT_CHECK_ACTION, allowedHostnames: [new URL(site).hostname], endpoints: ["/sign-up/email", "/request-password-reset"] });
  return {
    ...plugin,
    onRequest: ({ url, headers }, ctx) => {
      const others = new Headers(headers);
      others.delete(IP_HEADER);
      return plugin.onRequest(new Request(url, { headers: others }), ctx);
    },
  };
}

/** Tries to sign in with a password that may turn out wrong, one row each. */
const guesses = {
  id: "guesses",
  schema: { guess: { modelName: "login_guess", fields: { who: { type: "string", required: true, index: true }, since: { type: "date", required: true, index: true } } } },
};

/** How many emails went out in a day, to everyone together. */
const mailDay = {
  id: "mail-day",
  schema: { mailDay: { modelName: "login_mail_day", fields: { day: { type: "string", required: true, unique: true }, count: { type: "number", required: true } } } },
};

/** The switch that closes signing up: closed while there is a row. */
const signUpsClosed = {
  id: "sign-ups-closed",
  schema: { signUpsClosed: { modelName: "login_sign_ups_closed", fields: { since: { type: "date", required: true } } } },
};

/**
 * Whether everyone reads this address the same way. The page that asks about an agent says where the answer goes,
 * and an address like https://one.example\\@two.example names a different site to different programs.
 */
function isPlain(address) {
  if (typeof address !== "string" || !/^[\x21-\x7e]+$/.test(address) || address.length > MAX_ADDRESS || address.includes("\\") || !URL.canParse(address)) return false;
  const { protocol, host, username, password } = new URL(address);
  if (username || password || OPENS_A_SITE.test(protocol)) return false;
  const start = `${protocol}//${host}`;
  return !/^https?:$/.test(protocol) || (address.startsWith(start) && ["/", "?", undefined].includes(address[start.length]));
}

/** What an agent calls itself, and every place that a yes to it lets it send the answer to. */
export function about(client) {
  const places = (client.redirectUris ?? []).map((address) => {
    const { protocol, host, hostname } = new URL(address);
    if (["localhost", "127.0.0.1", "[::1]"].includes(hostname)) return "a program on this computer";
    return protocol === "https:" ? host : `an app on this device (${address})`; // in full, since some apps pass it on to a site
  });
  return { name: (client.name ?? "").replace(/\p{C}/gu, "").slice(0, MAX_NAME), places: [...new Set(places)] };
}

const MAX_NAME = 100, MAX_ADDRESSES = 10, MAX_ADDRESS = 300; // of an agent
/** Apps that open whatever site follows, so a page that says "an app" would be wrong. */
const OPENS_A_SITE = /^(?!https?:).*http|^(googlechromes?|firefox.*|microsoft-edge.*|brave|opera-.*|vivaldi|ddg.*|duckduckgo|intent|android-app):$/;
const MIN_PASSWORD = 10, MAX_PASSWORD = 128;
/** What a site allows unless its LIMITS setting, as JSON, says otherwise. */
const LIMITS = {
  mailsPerHour: 4, // to one person, wherever they are asked for
  mailsPerDay: 300, // to all new accounts together, and as many to all others
  guessesPerHour: 8, // at one name, from all browsers that never got in together, and from each one that did
};
export function limits(env) {
  try {
    const own = JSON.parse(env.LIMITS || "{}");
    if (Object.entries(own).every(([what, most]) => what in LIMITS && Number.isInteger(most) && most > 0)) return { ...LIMITS, ...own };
  } catch {}
  console.error("LIMITS can't be read, so the usual limits apply");
  return LIMITS;
}
const HOUR = 60 * 60 * 1000;

const digest = (ctx, ...of) => createHmac("sha256", ctx.context.secret).update(JSON.stringify(of)).digest("base64url");
const passwordOf = async (ctx, userId) => (await ctx.context.internalAdapter.findAccounts(userId)).find((a) => a.providerId === "credential")?.password;
const MAX_KNOWN = 5; // accounts that a browser is known in
/** The cookie of a browser that got into an account, or a few. It opens nothing. It only keeps the wrong guesses of others from counting here. */
const knownBrowser = (ctx) => ctx.context.createAuthCookie("known_browser", { maxAge: 365 * 24 * 60 * 60 });

/** What that cookie says, the latest account first: this browser's ID there, whose account, and which password it had. */
const knownIn = async (ctx) => ((await ctx.getSignedCookie(knownBrowser(ctx).name, ctx.context.secret)) || "").split("~").filter(Boolean).map((one) => one.split("."));

/** Whose wrong guesses this one counts with: this browser's own if it has been in the account by that name, else everyone's at the name. */
async function guesser(ctx, name) {
  for (const [browser, userId, password] of await knownIn(ctx)) {
    const user = await ctx.context.internalAdapter.findUserById(userId);
    if (user?.email === name && password === digest(ctx, "password", await passwordOf(ctx, userId))) return digest(ctx, "browser", browser, userId);
  }
  return digest(ctx, "name", name); // also for a name that nobody has, so the answer doesn't tell
}

/** Counted before the password is looked at, so that many tries at once don't get past. */
async function countGuess(ctx, most) {
  const name = ctx.body?.email;
  if (typeof name !== "string") return;
  const { adapter } = ctx.context, since = new Date();
  const who = await guesser(ctx, name.toLowerCase());
  await adapter.deleteMany({ model: "guess", where: [{ field: "since", operator: "lt", value: new Date(since - HOUR) }] });
  const { id } = await adapter.create({ model: "guess", data: { who, since } });
  if ((await adapter.count({ model: "guess", where: [is("who", who)] })) > most) {
    await adapter.delete({ model: "guess", where: [is("id", id)] }); // a try that was turned away doesn't make the wait longer
    throw new APIError("FORBIDDEN", { code: "TOO_MANY_GUESSES", message: "too many wrong passwords" });
  }
  ctx.context.guess = id;
}

/** The person got in, or proved that the address is theirs. A new password makes all browsers strangers again. */
async function rememberBrowser(ctx, userId) {
  if (ctx.context.guess) await ctx.context.adapter.delete({ model: "guess", where: [is("id", ctx.context.guess)] });
  const password = await passwordOf(ctx, userId);
  if (!password) return;
  const { name, attributes } = knownBrowser(ctx);
  const known = [[crypto.randomUUID(), userId, digest(ctx, "password", password)], ...(await knownIn(ctx)).filter(([, id]) => id !== userId)].slice(0, MAX_KNOWN);
  await ctx.setSignedCookie(name, known.map((one) => one.join(".")).join("~"), ctx.context.secret, attributes);
}

/**
 * The link in an email is the only way to set a password, for a new account and for a lost one.
 * So an account's password is never that of someone who signed up with an address that isn't theirs.
 * `later` holds what needs the login itself, once there is one.
 */
export function settings(env, database, send, later = {}) {
  // Better Auth would use a secret that everyone knows.
  if (!env.AUTH_SECRET || env.AUTH_SECRET.length < 32) throw new Error("AUTH_SECRET is missing or too short");
  return {
    appName: env.APP_NAME,
    baseURL: env.BASE_URL,
    secret: env.AUTH_SECRET,
    database,
    emailAndPassword: {
      enabled: true,
      requireEmailVerification: true,
      minPasswordLength: MIN_PASSWORD,
      maxPasswordLength: MAX_PASSWORD,
      revokeSessionsOnPasswordReset: true,
      // Again, for whoever got in between the clean-up below and the new password. That is saved by now, so the page should say so even if this fails.
      onPasswordReset: ({ user }) => later.finish(user.id).catch((error) => console.error("clearing up after a new password failed:", error.name)),
      // The page says the same either way, so only the owner of the address learns that it has an account.
      onExistingUserSignUp: ({ user }) => later.sendLink(user),
      sendResetPassword: async ({ user, url }) => {
        if (await later.mayMail(user)) await send((user.emailVerified ? resetMail : newMail)(env, user.email, url));
      },
    },
    emailVerification: { sendOnSignUp: true, sendVerificationEmail: ({ user }) => later.sendLink(user) },
    hooks: {
      // Whoever has the link owns the address. Before the password is saved, so that if this fails, the link still works.
      before: createAuthMiddleware(async (ctx) => {
        if (ctx.path === "/oauth2/register") {
          const { redirect_uris: addresses, client_name: name } = ctx.body ?? {};
          if (Array.isArray(addresses) && (addresses.length > MAX_ADDRESSES || !addresses.every(isPlain)))
            throw new APIError("BAD_REQUEST", { error: "invalid_redirect_uri", error_description: `at most ${MAX_ADDRESSES} redirect addresses of up to ${MAX_ADDRESS} characters, in plain ASCII, not through a browser, without a user name, a default port or a backslash` });
          if (name?.length > MAX_NAME) throw new APIError("BAD_REQUEST", { error: "invalid_client_metadata", error_description: `client_name can have ${MAX_NAME} characters` });
          return;
        }
        if (ctx.path === "/sign-in/email") return countGuess(ctx, limits(env).guessesPerHour);
        const chosen = ctx.body?.newPassword?.length;
        if (ctx.path !== "/reset-password" || !(chosen >= MIN_PASSWORD && chosen <= MAX_PASSWORD)) return;
        const found = await ctx.context.internalAdapter.findVerificationValue(`reset-password:${ctx.body.token}`);
        if (!found || found.expiresAt <= new Date()) return;
        ctx.context.choosing = found.value;
        await later.takeBack(found.value);
      }),
      // These take a moment. If a new password was saved meanwhile, the clean-up may have come too early for what they made, so they look again.
      after: createAuthMiddleware(async (ctx) => {
        const { internalAdapter, password, newSession, session, authCookies, secret } = ctx.context;
        if (ctx.path === "/oauth2/consent" && session && ctx.body.accept) {
          const token = await ctx.getSignedCookie(authCookies.sessionToken.name, secret);
          if (token && (await internalAdapter.findSession(token))) return;
          await later.forget(session.user.id, new URLSearchParams(ctx.body.oauth_query).get("client_id"));
          throw new APIError("UNAUTHORIZED", { code: "SIGNED_OUT", message: "signed out meanwhile" });
        }
        if (ctx.path === "/reset-password" && ctx.context.returned?.status === true) {
          // The password is saved by now, so the page should say so even if this fails.
          return rememberBrowser(ctx, ctx.context.choosing).catch((error) => console.error("remembering a browser failed:", error.name));
        }
        const byProvider = ctx.path?.startsWith("/callback");
        if (!newSession || !(byProvider || ctx.path === "/sign-in/email")) return;
        const mine = (await internalAdapter.findAccounts(newSession.user.id)).find((a) => a.providerId === (byProvider ? ctx.params.id : "credential"));
        if (mine && (byProvider || (await password.verify({ hash: mine.password, password: ctx.body.password })))) return rememberBrowser(ctx, newSession.user.id);
        await internalAdapter.deleteSession(newSession.session.token);
        if (byProvider) throw ctx.redirect("/sign-in");
        throw new APIError("UNAUTHORIZED", { code: "INVALID_EMAIL_OR_PASSWORD", message: "the password has changed" });
      }),
    },
    socialProviders: providers(env),
    databaseHooks: {
      user: {
        create: {
          // A provider's word opens the account for good, also after the address's owner has taken it back. So it has to be about that owner.
          before: async (user, ctx) => {
            // Every new account passes here, whichever way it comes.
            if (await later.isClosed()) throw new APIError("FORBIDDEN", { code: "SIGN_UPS_CLOSED", message: "no new accounts now" });
            if (ctx?.path?.startsWith("/callback") && !user.emailVerified) throw new APIError("FORBIDDEN", { code: "ADDRESS_NOT_CONFIRMED", message: "address not confirmed" });
            if (ctx?.path === "/sign-up/email") return { data: { name: "" } }; // nobody is asked for one
          },
        },
      },
    },
    onAPIError: { errorURL: "/sign-in" },
    // Without /token, which would give a signed-in browser a token that isn't meant for agents.
    disabledPaths: ["/token"],
    rateLimit: {
      enabled: true,
      storage: "database", // memory isn't shared between Workers
      customRules: { "/sign-up/email": { window: 60, max: 3 } }, // it sends an email
      ...table("rate_limit"),
    },
    advanced: { ipAddress: { ipAddressHeaders: [IP_HEADER] } },
    telemetry: { enabled: false },
    user: table("user"),
    session: { ...table("session"), expiresIn: 30 * 24 * 60 * 60 }, // since the last visit, give or take a day
    account: { ...table("account"), encryptOAuthTokens: true },
    verification: { ...table("verification"), storeIdentifier: "hashed" },
    plugins: [
      mailCount,
      signUpsClosed,
      guesses,
      mailDay,
      ...(botCheck(env) ? [captchaWithoutAddress(botCheck(env), env.BASE_URL)] : []),
      jwt({ disableSettingJwtHeader: true, schema: { jwks: table("jwks") } }),
      mcp({
        loginPage: "/sign-in",
        consentPage: "/connect",
        resource: `${env.BASE_URL}/mcp`,
        scopes: ["offline_access"], // to stay connected. Nobody's email or name goes to an agent's maker
        // Agents introduce themselves. They get nothing until someone signs in and says yes to them.
        allowDynamicClientRegistration: true,
        allowUnauthenticatedClientRegistration: true,
        clientRegistrationDefaultApplicationType: "infer",
        schema: oauthTables,
      }),
    ],
  };
}

/** Take back someone's yes to one agent, or to all of them. */
export async function forget(auth, userId, clientId) {
  const { adapter } = await auth.$context;
  const where = [is("userId", userId), ...(clientId ? [is("clientId", clientId)] : [])];
  await adapter.deleteMany({ model: "oauthConsent", where });
  await adapter.deleteMany({ model: "oauthRefreshToken", where });
}

/** Someone's login, with all that belongs to it. The database takes the sessions, linked providers, agents and tokens with it. */
export async function deletePerson(auth, userId) {
  const { adapter, internalAdapter } = await auth.$context;
  await adapter.deleteMany({ model: "verification", where: [{ field: "value", operator: "contains", value: userId }] }); // links in emails, and agents' codes
  await adapter.updateMany({ model: "oauthClient", where: [is("userId", userId)], update: { userId: null } }); // others may use an agent that they registered
  await internalAdapter.deleteUser(userId);
}

const DAY = 24 * HOUR;
const UNFINISHED_KEPT = 7 * DAY; // sign-ups whose link nobody opened, and agents that nobody said yes to

/** Clear what nobody needs any more. The reader asks for it once a day. */
export async function tidy(auth, db) {
  const { adapter } = await auth.$context;
  const now = new Date(), before = (field, value) => ({ field, operator: "lt", value });
  const unfinished = before("createdAt", new Date(now - UNFINISHED_KEPT));
  // Nobody has been in an account whose address isn't confirmed, so there is nothing in it.
  await adapter.deleteMany({ model: "user", where: [is("emailVerified", false), unfinished] });
  for (const model of ["session", "verification", "oauthRefreshToken", "oauthAccessToken"]) await adapter.deleteMany({ model, where: [before("expiresAt", now)] });
  await adapter.deleteMany({ model: "guess", where: [before("since", new Date(now - HOUR))] });
  await adapter.deleteMany({ model: "mailDay", where: [before("day", new Date(now - UNFINISHED_KEPT).toISOString().slice(0, 10))] });
  // In one statement, so that a yes that comes meanwhile counts.
  await db.prepare('DELETE FROM login_oauth_client WHERE "createdAt" < ? AND NOT EXISTS (SELECT 1 FROM login_oauth_consent c WHERE c."clientId" = login_oauth_client."clientId")')
    .bind(unfinished.value.toISOString()).run();
  return { done: true };
}

/** Whether people can sign up. With `open`, set that first. */
export async function signUps(auth, open) {
  // A new account is saved in a transaction, which anything else would wait for.
  const adapter = await getCurrentAdapter((await auth.$context).adapter);
  if (open === true) await adapter.deleteMany({ model: "signUpsClosed", where: [] });
  const isOpen = (await adapter.count({ model: "signUpsClosed" })) === 0;
  if (open !== false || !isOpen) return { open: isOpen };
  await adapter.create({ model: "signUpsClosed", data: { since: new Date() } });
  return { open: false };
}

export function login(env, database, send) {
  const later = {
    isClosed: () => signUps(auth).then(({ open }) => !open),
    forget: (userId, clientId) => forget(auth, userId, clientId),
    sendLink: ({ email }) => auth.api.requestPasswordReset({ body: { email, redirectTo: "/reset" } }),
    async mayMail(user) {
      return (await later.mayMailPerson(user)) && (await later.mayMailToday(user.emailVerified ? "people" : "sign-ups"));
    },
    /** So that a flood of sign-ups can't run up a bill, or get the domain marked as a sender of spam. People who have an account get theirs counted apart. */
    async mayMailToday(who) {
      const { adapter } = await auth.$context;
      const day = `${new Date().toISOString().slice(0, 10)} ${who}`;
      if (!(await adapter.findOne({ model: "mailDay", where: [is("day", day)] }))) await adapter.create({ model: "mailDay", data: { day, count: 0 } }).catch(() => {}); // another request was first
      const counted = await adapter.incrementOne({ model: "mailDay", where: [is("day", day), { field: "count", operator: "lt", value: limits(env).mailsPerDay }], increment: { count: 1 } });
      if (!counted) console.error("no more emails today");
      return Boolean(counted);
    },
    /** So nobody can have someone's mailbox filled from many addresses. Counted roughly: two at once may both pass. */
    async mayMailPerson({ id }) {
      const { adapter } = await auth.$context;
      const where = [is("userId", id)], now = new Date();
      const sent = await adapter.findOne({ model: "mailCount", where });
      if (!sent) return Boolean(await adapter.create({ model: "mailCount", data: { userId: id, count: 1, since: now } }));
      const again = now - new Date(sent.since) > 60 * 60 * 1000;
      if (!again && sent.count >= limits(env).mailsPerHour) return false;
      await adapter.update({ model: "mailCount", where, update: again ? { count: 1, since: now } : { count: sent.count + 1 } });
      return true;
    },
    /** For someone who proved that the account's address is theirs: whoever else is in it is out, agents too. */
    async takeBack(userId) {
      const { internalAdapter } = await auth.$context;
      await later.shutOut(userId);
      await internalAdapter.updateUser(userId, { emailVerified: true });
    },
    /** In this order, since a linked provider could open a new session, and a session could connect an agent again. */
    async shutOut(userId) {
      const { internalAdapter } = await auth.$context;
      for (const { id, providerId } of await internalAdapter.findAccounts(userId)) if (providerId !== "credential") await internalAdapter.deleteAccount(id);
      await internalAdapter.deleteUserSessions(userId);
      await forget(auth, userId);
    },
    /** Once the new password is saved. */
    async finish(userId) {
      const { adapter } = await auth.$context;
      await adapter.deleteMany({ model: "verification", where: [is("value", userId)] }); // the links from other emails
      await later.shutOut(userId);
    },
  };
  const auth = betterAuth(settings(env, database, send, later));
  return auth;
}
