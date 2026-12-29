# Set up your own Actually Good Internet

A few posts worth reading, then you're done.

This is a private reader for the web: you describe topics, and once a day each gets a short edition
of posts from feeds and Bluesky, picked by an AI model. It runs in your own Cloudflare account, and only you can open it.

Everything below happens in a browser. This folder is the whole app.

## What you need

| | What for | Cost |
|---|---|---|
| GitHub or GitLab account | Holds your copy of the code | Free |
| [Cloudflare](https://dash.cloudflare.com/sign-up) account on the **Workers Paid** plan | Runs the reader. The free plan stops the work after 10 ms, which is too short | $5 a month |
| Cloudflare Zero Trust, **Free** plan | The sign-in | Free, but asks for payment details |
| [OpenRouter](https://openrouter.ai/settings/keys) key, with a few dollars of credit | The AI model | By use, limited by `DAILY_TOKEN_BUDGET` |
| [Bluesky app password](https://bsky.app/settings/app-passwords) | Optional: topics can search Bluesky | Free |
| [Tavily](https://app.tavily.com/) key | Optional: finds feeds on the web when you draft a topic | Free for light use |

## 1. Deploy

[![Deploy to Cloudflare](https://deploy.workers.cloudflare.com/button)](https://deploy.workers.cloudflare.com/?url=https://github.com/critesjosh/actually-good-internet/tree/main/spike/worker)

Cloudflare copies the code to your GitHub or
GitLab account, creates the database and asks for your OpenRouter key. You can add the optional keys
[later](#change-the-settings). Keep the suggested build and deploy commands.

If the deploy fails with an error about D1 or permissions, see [When something doesn't work](#when-something-doesnt-work).

## 2. Turn on the sign-in

Open the reader's address, which Cloudflare shows after the deploy and which ends in `workers.dev`. Until this step is done
it shows only instructions, to everyone.

1. In Cloudflare, open **Workers & Pages**, then your reader (`actually-good-internet`, unless you gave it another name), then its **Access** tab. The first time, Cloudflare
   asks you to set up Zero Trust. Pick the Free plan.
2. Select **Protect this Worker behind Access**, then **All traffic**.
3. Under **Authentication policy**, let in only your own email address. **Everyone you let in can read and change everything.**
4. Select **Apply Access**, wait a minute, then open the reader again and sign in.
5. Select **Open my reader**. From then on it accepts only this sign-in.
6. Open the address in a private window, and check that it asks you to sign in.

## 3. Check your keys and pick topics

The reader now shows a setup page. It checks each key, and lets you describe a topic in a sentence or start from an example.
On the page of a new topic, **Build it now** makes the first edition. After that they are built every day at 11:00 UTC.

You can open the setup page again at `/setup`.

## Change the settings

- **Keys:** in Cloudflare, open the reader, then **Settings > Variables and Secrets**. Add each as a **Secret**, then select **Deploy**.
  The optional ones are `BLUESKY_HANDLE` (like `name.bsky.social`) with `BLUESKY_APP_PASSWORD`, and `TAVILY_API_KEY`.
- **Everything else** is in `wrangler.jsonc` in your copy of the code: the time of the daily run (`crons`), the model and
  the daily limit (`vars`). Change it there, not in Cloudflare, since the next deploy puts back what the file says.
  You can edit the file on GitHub. Saving it to the main branch deploys it.

## Get updates

Your copy doesn't update by itself. To get the latest version:

1. Open your copy on GitHub, then **Code > Codespaces > Create codespace on main**. On your own computer, a clone with git, Python and Node works too.
2. In its terminal, run `npm run update`.
3. If it lists settings to add, add them to `wrangler.jsonc`.
4. Run the `git` commands it shows. Cloudflare then updates the database and deploys the new version.

An update replaces the code and leaves `wrangler.jsonc` and files you added alone. Your topics, editions and saved posts are in the database, not in the code.
If you changed the code yourself, an update replaces those changes too, so look at `git diff` before you commit.

## Optional extras

**Read an edition in a feed reader.** Turn on the feed on the topic's edit page. Feed readers can't sign in, so Access has to let
those addresses through: under **Zero Trust > Access controls > Applications**, edit the reader's application, then
**Destinations > Manage public paths**, and add `/feeds/*`. Anyone who has a feed's address can then read it.

**Connect an AI agent**, such as Claude, at `https://<your address>/mcp`. In the same Access application, under
**Advanced settings**, turn on **Managed OAuth** and allow the agents you use. An agent can then use the whole reader, so
connect only ones you trust.

**Use your own domain.** In Cloudflare, open the reader, then **Settings > Domains & Routes**, and add it. Access guards it
too. Add it to `wrangler.jsonc` as `"routes": [{ "pattern": "reader.example.com", "custom_domain": true }]`, so that deploys keep it.

## When something doesn't work

**The deploy fails, or the reader says "The database isn't ready".** The token that builds the reader probably can't change databases.
In Cloudflare, open **My Profile > API Tokens**, edit the token of this build, and add the permission **Account > D1 > Edit**.
Then retry the build from the reader's **Deployments** or **Builds** page.

**It says "Cloudflare Access sign-in required" although you signed in.** The Access application was probably deleted and made
again, so its tag changed. Copy the **Application Audience tag** from the application in Zero Trust, and add it to `vars` in
`wrangler.jsonc` as `"ACCESS_AUD": "<the tag>"`. It wins over the one chosen on the first visit.

**An edition stays empty.** Open `/setup` and check the keys. The foot of an edition lists feeds that didn't answer.

## Work on it from a computer

With [uv](https://docs.astral.sh/uv/) and Node installed:

```sh
npm install
cp .dev.vars.example .dev.vars   # fill in your keys
npm test
npm run dev
```

To use the pages under `npm run dev`, add `"access": { "dev": { "aud": "local" } }` to `wrangler.jsonc`, and don't commit it.

To deploy without the button, run `npx wrangler d1 create reader`, put the ID it prints in `wrangler.jsonc`, then `npm run deploy`.
Add the keys with `npx wrangler secret put OPENROUTER_API_KEY`, and so on.
