// The login, as a Worker that only the reader can reach, through its LOGIN binding. The reader passes
// on what comes from outside under /api/auth/ and /.well-known/. The /internal/ paths are for itself.
import { requireMcpAuth } from "@better-auth/mcp";
import { about, botCheck, deletePerson, forget, login, providers, signUps, tidy } from "./auth.js";

const person = (user) => ({ id: user.id, email: user.email, verified: user.emailVerified });
const is = (field, value) => ({ field, value });

/** Whose browser this is, by its cookie. The answer may renew that cookie. */
async function who(auth, request) {
  const { response, headers } = await auth.api.getSession({ headers: request.headers, returnHeaders: true });
  return Response.json({ user: response ? person(response.user) : null }, { headers });
}

/** The agents that the person behind the cookie said yes to. With an `id` in the body, that one is disconnected. */
async function agents(auth, request) {
  const found = await auth.api.getSession({ headers: request.headers });
  if (!found) return Response.json({ agents: [] }, { status: 401 });
  const { adapter } = await auth.$context;
  const mine = is("userId", found.user.id);
  if (request.method === "POST") {
    const { id } = await request.json();
    if (!id) return new Response(null, { status: 400 }); // or it would be all of them
    await forget(auth, found.user.id, id);
    // Tokens are dated to the second. After this, one from before can't pass for one from a new yes.
    await new Promise((done) => setTimeout(done, 1000));
  }
  const said = await adapter.findMany({ model: "oauthConsent", where: [mine] });
  const clients = await Promise.all(said.map(({ clientId }) => adapter.findOne({ model: "oauthClient", where: [is("clientId", clientId)] })));
  return Response.json({ agents: said.map((s, n) => ({ id: s.clientId, name: clients[n] ? about(clients[n]).name : null, since: s.createdAt })) });
}

/** An agent that asks for a yes. */
async function client(auth, id) {
  const { adapter } = await auth.$context;
  const found = id && (await adapter.findOne({ model: "oauthClient", where: [is("clientId", id)] }));
  return found ? Response.json(about(found)) : new Response(null, { status: 404 });
}

/** The providers that open this account. */
async function linked(auth, request) {
  const found = await auth.api.getSession({ headers: request.headers });
  if (!found) return Response.json({ linked: [] }, { status: 401 });
  const accounts = await (await auth.$context).internalAdapter.findAccounts(found.user.id);
  return Response.json({ linked: accounts.map((a) => a.providerId).filter((id) => id !== "credential") });
}

/** Delete the person behind the cookie, which goes too. Their `id` tells whether another request did that already. */
async function remove(auth, request) {
  const { id } = await request.json();
  const found = await auth.api.getSession({ headers: request.headers });
  if (!found && !(await (await auth.$context).internalAdapter.findUserById(id))) return Response.json({ deleted: true });
  if (found?.user.id !== id) return new Response(null, { status: 401 });
  const { headers } = await auth.api.signOut({ headers: request.headers, returnHeaders: true });
  await deletePerson(auth, found.user.id);
  return Response.json({ deleted: true }, { headers });
}

/** Which of these people are no longer there. */
async function gone(auth, ids) {
  const { adapter } = await auth.$context;
  const there = new Set();
  for (let n = 0; n < ids.length; n += 50) // D1 takes 100 values
    for (const { id } of await adapter.findMany({ model: "user", where: [{ field: "id", operator: "in", value: ids.slice(n, n + 50) }] })) there.add(id);
  return ids.filter((id) => !there.has(id));
}

export function handler(auth, env) {
  // The answer to a token that is missing or bad tells an agent where to sign in, so the reader passes it on.
  const signInFirst = requireMcpAuth(auth, () => new Response(null, { status: 500 }), { resource: `${env.BASE_URL}/mcp` });
  /** Whose agent this is, by its token. A token works on for a while by itself, so the yes it came from is looked up each time. */
  const agent = requireMcpAuth(auth, async (request, { sub, azp, client_id, iat }) => {
    const { adapter, internalAdapter } = await auth.$context;
    const user = sub && (await internalAdapter.findUserById(sub));
    const yes = user && (await adapter.findOne({ model: "oauthConsent", where: [is("userId", sub), is("clientId", azp ?? client_id)] }));
    const since = yes && Math.floor(new Date(yes.createdAt).getTime() / 1000); // a token from before belongs to a yes that was taken back
    return yes && iat >= since ? Response.json({ user: person(user) }) : signInFirst(new Request(request.url, { method: "POST" }));
  }, { resource: `${env.BASE_URL}/mcp` });

  return async (request) => {
    const { pathname, searchParams } = new URL(request.url);
    if (pathname === "/internal/who") return who(auth, request);
    if (pathname === "/internal/agent") return agent(new Request(`${env.BASE_URL}/mcp`, { method: "POST", headers: request.headers })); // the address that a DPoP proof is about
    if (pathname === "/internal/agents") return agents(auth, request);
    // The reader checks that it is the owner who asks to change it.
    if (pathname === "/internal/sign-ups") return Response.json(await signUps(auth, request.method === "POST" ? (await request.json()).open : undefined));
    if (pathname === "/internal/client") return client(auth, searchParams.get("id"));
    if (pathname === "/internal/linked") return linked(auth, request);
    if (pathname === "/internal/delete" && request.method === "POST") return remove(auth, request);
    if (pathname === "/internal/gone" && request.method === "POST") return Response.json({ gone: await gone(auth, (await request.json()).ids) });
    if (pathname === "/internal/tidy" && request.method === "POST") return Response.json(await tidy(auth, env.DB));
    if (pathname === "/internal/providers") return Response.json({ providers: Object.keys(providers(env)) });
    if (pathname === "/internal/bot-check") return Response.json({ siteKey: botCheck(env)?.siteKey ?? null });
    return auth.handler(request);
  };
}

export default {
  async fetch(request, env, ctx) {
    // Not awaited, so the time an answer takes doesn't tell whether an address has an account.
    const send = async (mail) => ctx.waitUntil(env.EMAIL.send(mail).catch((error) => console.error("sending an email failed:", error.code ?? error.name)));
    return handler(login(env, env.DB, send), env)(request);
  },
};
