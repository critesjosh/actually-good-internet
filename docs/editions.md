# Daily editions and the reading site

Once a day the Worker builds one edition per topic ("feed" in the code) and
serves it at `agi.agenticpossible.com`. The pages are plain HTML from the Worker, with
almost no JavaScript and no separate web app to build.

## What is switched on

Some parts below work only once they are set up. At `agi.agenticpossible.com`, as of December 29, 2026:

| Part | State |
| --- | --- |
| [Login](#login): email, Google, GitHub | On. The owner's account is claimed |
| Signing up | Open to everyone since December 29, 2026 (UTC). The owner can close it under **Settings > Account** |
| Cloudflare Access | Lets everyone through: its application has a policy with the action **Bypass** for **Everyone**. Taking that policy out makes the whole site private again |
| [Agents](#connect-an-agent) | Sign in through the login. One connected before December 28 has to be removed and added again. Claude on the web works on the live site, and Claude Code with the same login on a local copy. No other assistant has been tried |
| [Home page](#the-public-pages) | On, for whoever isn't signed in |
| [Public board](#the-public-board) | On wherever there is a login and a contact address |
| [Paid plan](#the-paid-plan) and [codes](#codes-for-the-paid-plan) | On, with real payments through Stripe |
| Old address, `ag.agenticpossible.com` | Sends browsers to the new one |

Update this table when one of them changes.

## Change topics or sources

Use **Topics** on the site. Each topic has what you want from it, what to look
for and avoid, RSS feeds, and Bluesky searches. Changes count from the next
edition. The first edition of a new topic is started when it is added,
which counts as one of the day's builds. If it can't be started, **Build it now** is on its page, and the daily run comes anyway. Emptying the feeds or the Bluesky searches switches that kind off, and
posts already fetched from an RSS feed you removed no longer enter new editions.

**Add a topic** starts from a sentence, or from a [topic file or OPML](formats.md#topics-as-files). The model drafts a name, what to look
for, Bluesky searches and feeds, and the draft opens in the topic form to edit. Your
sentence stays word for word as what you want. "Avoid" is filled only if you said
what you don't want.
The draft also sets the language of the posts to search for, which every topic now has in its form.
Your sentence goes to the model through OpenRouter.
Nothing is saved until you press **Add topic**. A draft is two requests
within `DAILY_TOKEN_BUDGET`. If the model can't answer, the form opens with just
your sentence. The empty form is still there under **Fill in the form yourself**.

For feeds, the model writes 5 web searches, which go to Tavily if `TAVILY_API_KEY`
is set, and names up to 12 websites from memory, some of which may not exist. It also
names hashtags, communities and YouTube channels for the topic (see [Social networks](#social-networks)). The
app visits up to 40 of those sites and up to 12 feeds on networks right away, for 20 seconds in all, and keeps one only if it has a
feed with posts from the last year and the model then finds that its latest posts
suit the topic. The best 8 are listed above the form with their latest post. If none
is left, or a minute has passed, the page says that the topic would read only Bluesky. Tavily's terms don't
allow keeping its results, so they only say where to look: everything shown or
judged comes from the sites themselves.

### Social networks

A draft looks on these networks too. The names come from the topic, never from a list in the app, and each
feed is judged like any other. At most 2 feeds from one network are in a draft, and 1 hashtag.

- **Bluesky:** searched by phrase, in its own box of the topic form.
- **Mastodon:** the feed of a hashtag on mastodon.social, which holds its 20 newest posts there. It needs 5 posts from the last 60 days.
- **Lemmy:** the newest posts of a community. The app asks lemmy.world for communities by name, on any server, and
  uses those with at least 20 active people a month.
- **YouTube:** a channel's newest 15 videos, with title and description. The app doesn't watch videos or read what is said in them.
- **Tumblr, Medium and Substack:** single blogs, found as websites. Forums and Stack Exchange sites are found the same way.

These need no account, and their feeds are lines under **Feeds**, so you can add others by hand. Drafting sends the names above to
mastodon.social, lemmy.world and youtube.com, not your sentence.

Not included (checked in December 2026): Reddit ended its feeds and stopped taking new API requests. Tumblr's hashtag pages turn apps away.
X charges for each post read. Facebook, Instagram, Threads, TikTok and LinkedIn offer no open feeds.

Changing what you want, look for or avoid has the model rank posts again.
A topic with 75 new posts used about 18,000 tokens in the first live run, so
`DAILY_TOKEN_BUDGET` (600,000 per UTC day, set in `wrangler.jsonc`) has room for
about 30 topics on such a day. Over four days in December, a topic used about 13,000 on average, which
makes it about 45. Past that, an edition falls back to keyword order and says so.
That budget is for the owner's topics. Other accounts have [limits](#limits) of their own.
A batch is only sent if its upper bound, about 37,000 tokens for English posts,
still fits, so ranking stops a little before the budget is used up.

Removing a topic stops its editions and hides it. It can be brought back from the same page.
The owner's removed topics are kept. Those of other [accounts](#accounts) are deleted for good after 30 days, or sooner once there are more than 20.

Topics are stored in the `topics` table. A new reader has none. Its setup page offers
example sentences to draft a first topic from (`EXAMPLES` in `spike/worker/src/reader_core/setup.py`),
meant for anyone. The topics in `feeds.py` are only for the local command below.

### Someone's first visit

Someone who signed up and has no topics yet lands on `/start`. It asks one question, "What do you wish you read more about?".
The answer is drafted like any other sentence, but the topic is added at once, without the form, and its first edition is started.
The form opens only if the model can't draft or something is missing. Where there is a [board](#the-public-board), the page also offers up to 8 of its
topics to subscribe to with one press: one from each category in turn, the [starter topics](#starter-topics) first, and only topics that have an edition.
They are offered again while the first edition is being built.

Under the editions of that first day, a box asks what the reader does or already knows, if their [profile](#profile) is empty. The answer goes in
"What you know well". Nothing else asks for it, and the next day the box is gone.

The owner of a new copy starts at `/setup` instead.

## How an edition is built

1. **Gather.** Fetch up to 30 posts per source. A source that fails is listed at
   the foot of the page and doesn't stop the edition.
2. **Shortlist.** Take up to 75 posts the feed hasn't seen, one from each source
   in turn. Longer posts go before one-line notes, and feeds listed as
   favorites get four turns to everyone else's one.
3. **Rank.** The model scores them in batches of 25. Scores are saved, so each
   post is paid for once, and a good post that missed out can appear later.
4. **Publish.** Up to 10 focused and 5 exploratory posts, at most 2 per author.
   Slots stay empty when nothing scores high enough.

A post appears at most once per feed. Running twice on the same UTC day changes
nothing. If nothing qualifies, nothing is published and a later run can fill the
day. If ranking fails and leaves nothing to show, the edition falls back to
keyword order for the posts the model didn't judge, says so, and shows the matching
words in place of the model's notes.

Once a day the Worker asks Bluesky which saved posts still exist, and
removes the text of those that don't. It checks up to 1,000 a day, starting with
those it hasn't checked for longest. A removed post stays removed. RSS has no such signal.

The page shows each post's title, linked to the original, and a one-sentence note
from the model on why it was picked. It shows none of the post's text, except that
a post without a title, like any on Bluesky, gets the start of its first line
instead. Of an author's name and address in a feed, like `Ann Braun (noreply@blogger.com)`, pages, RSS feeds and agents get only the name.
The Saved page does show text: an excerpt of articles, and Bluesky posts whole. A saved post has a Like button for each current topic whose edition showed it.

## Saved posts

**Save** under a post keeps it on the **Saved** page, whatever happens to its
topic. If the author deletes a saved Bluesky post, its text goes from there too.

## Likes

**Like** under a post in an edition records the post, the topic and the time in
the `likes` table, and can be undone. Likes gently shape that topic's later
editions, in two ways:

- **Similar posts.** The model sees the titles (or opening words) of the latest
  10 liked posts, and may score a post slightly higher for being like them.
  This works on posts ranked after the like; earlier scores stay.
- **Same authors.** A post by a liked author gets 0.05 added to its score when
  posts are put in order.

New voices keep their place: a post must reach the usual minimum score by itself,
an author still gets at most 2 posts, and author likes don't count in the
exploratory slots. Undoing a like ends both effects for later runs. Liked posts'
titles go to the ranking model's provider, like the posts being ranked.

## Not for me

**Not for me** under a post in an edition asks why, and each answer does something else to that topic's later editions:

| Answer | What the model is told, with the titles of the latest 10 such posts | Also |
|---|---|---|
| **Less like this** | Score posts close to these in theme, angle or kind clearly lower | Its author's posts get 0.05 taken off when posts are put in order, exploratory ones too. In a feed with several writers, only that writer's, unless the post was unsigned |
| **I already know this** | Score introductions and repeats of this lower, and posts that go deeper higher | |
| **Not on topic** | Work out why these don't belong, and leave out posts that don't for the same reason, also as exploratory | |

The answers steer the model and don't block anything, so a similar post can still come through. They count for posts ranked from then on;
only the 0.05 also counts for posts that were scored earlier. Keyword order uses none of this.
They don't change the topic itself, or which feeds and people are suggested.

The post stays in the edition, dimmed, with a line that says what the app learned and an Undo. A post has one answer per topic: **Not for me** replaces a like and the other
way around, so a liked post doesn't offer it. The model is told not to mention these answers in its notes, but on the [public board](#the-public-board) a note can still hint at them, and the page to post says so.
The choices are a menu that the browser itself opens, so this works without scripts. Answers are in the `not_for_me` table.

## Saying what to change

Under an edition, or on a topic's **Changes** page, say in your own words what
would make it better. The model answers with up to 4 changes to what the topic
looks for, avoids or searches on Bluesky. Each can be edited and accepted, or
dismissed, and nothing changes until then. It can't change your own description
of the topic or its feeds.

Accepted changes count from the next edition. As with editing the topic, a change
to what it looks for or avoids has the model rank posts again. The history on the
same page undoes an accepted change and keeps edits made since.

Your comment, the topic's lists and the titles in that edition go to the ranking
model's provider. Titles are marked as untrusted, and an answer can only become a
suggestion. Comments and decisions are kept in the `topic_changes` table.

## Profile

**Settings > Profile** holds what you choose to say about yourself, in three optional boxes:
what you know well, what you're learning, and anything else. The model gets it
with every batch of posts and suggested feeds it judges, in all topics. It is
told to score introductions to things you know well lower and clear ways into
things you're learning higher, while the topic still decides what is relevant.

Only what you type is stored, in the `profile` table, and nothing is worked out
from what you like or save. It isn't part of a topic, so sharing a topic
wouldn't share it. It is sent as written to the model's provider through
OpenRouter. The site says so next to the boxes.

A change counts from the next edition. Like editing a topic, it has the model
rank posts again, here in every topic: posts not shown yet need a new score
before they can appear, up to 75 per topic a day, and new feeds are suggested
only from links in posts scored since. A site already turned down for a topic is
still skipped until its 14 days are up. If you change the profile while an
edition is being built, posts ranked before the change are usually left out of
it, and feeds found before it may still be suggested. Emptying the boxes removes
the profile, and ranking goes back to the scores from before it. Keyword order
and the local command below don't use it.

After the boxes are emptied, the text stays in D1's own backups (Time Travel)
for up to 30 days. If an agent changed the profile, the list of its changes keeps the text
from before and after for the Undo button, for up to 90 days. Saving the profile on the site clears that.
No other copy is kept on purpose: Workflow step results and error notes leave it out. The model is told not to mention the reader in its
notes on why posts were picked, but nothing enforces that, so a published note could
still hint at the profile.

## Suggested feeds

**Suggested** lists feeds that posts led to, by topic, each with why it might fit.
Its recent posts and where it was linked are under **Details**. **Add** puts a feed in that
topic's own list, starting with the next edition. **Dismiss** hides it from
that topic for good, unless you bring it back from the foot of the page. Nothing is added by itself.

On this page, on **People** and on a topic's suggested changes, a card disappears
without a reload once you add, save, accept or dismiss it. A small script does
that. The page's security policy allows our scripts by their hash, so no other can
run. Without JavaScript the buttons still work, by reloading the page.

After the editions are built, each run does this for every topic:

1. **Collect.** Take links to other sites from posts of the last 30 days that
   scored well enough for an edition. Sites the topic already follows are left
   out, and so are files and big platforms, companies, newspapers and publishers
   (the list is in `suggest.py`).
2. **Look.** Visit one new site from each post in turn, the best posts first, and
   read the feed address that its home page, or else the linked page, advertises.
   If neither names one, try `/feed`, `/rss.xml`, `/atom.xml` and `/index.xml`.
   It stops at 6 feeds, 20 sites or 4 minutes.
3. **Judge.** The model scores each feed against the topic by its latest 8
   post titles, and those from 0.4 up are suggested. The limit is low because the
   same feed scored between 0.43 and 0.73 in four runs, and you decide anyway.
   This is one request per topic, within `DAILY_TOKEN_BUDGET`. Its cost
   is recorded in `edition_runs` under `<topic>:suggestions`. The score and reason
   of a feed that was turned down stay in `feed_suggestions`.

A site with no feed, or no match, is looked at again after 14 days at the
earliest, and one that was down after 3. A feed over the 5 MB limit, or with
nothing new for a year, counts as no feed. A blog whose latest posts are mostly ones the topic already gets from its
own feeds is taken for the same blog. One suggestion is kept per topic and host name, so of several blogs
under one host only the first is found.

A feed is refused if it has far more markup than an ordinary one, since reading it could take minutes (`MAX_TAGS` and what follows it in `rss.py`).

Links in posts are untrusted. Only public http(s) addresses are fetched, without
the link's query string, and redirects and sizes are checked as for any source.

## People

**People** lists a few people per topic whose posts fit it, with links, the posts
themselves and a short reason. **Save** keeps someone at the foot of the page and
**Dismiss** hides them from that topic. The app only reads public pages and
profiles. It never follows or contacts anyone.

After the feed suggestions, each run does this for every topic:

1. **Collect.** Take up to 3 authors from the topic's feeds with at least 2 good
   posts, 3 Bluesky authors of good posts (reading up to 8 accounts to find them), and 3 people from Bluesky profile
   searches with the topic's own search phrases. Authors you liked go first.
2. **Look.** For Bluesky accounts, read the full profile and recent posts. Someone
   needs 2 posts on the topic: ones already found good, or others from the last year.
   For feeds, only signed posts count: ones that name their author, or in an Atom feed
   take the feed's. An unsigned post in an RSS feed may be a guest's, so an RSS feed that
   never signs its posts suggests nobody. A feed's
   author is linked by the feed's home page if their posts are on that site, not by an account, even if their site
   links to one: that can be a friend's or a colleague's. If the
   home page is a profile or on another site, there is no link. A feed gives only a
   name, so its card says "posts signed" with that name: two writers who share one, with
   no address to tell them apart, share a card. One person can also be listed
   twice, by their site and by their Bluesky account.
3. **Judge.** The model scores the people by their posts. Someone needs a score of 0.6, more than a post does.
   For those who reach it, a second request asks who is behind the name. Organizations, projects and channels are
   left out, and so is someone who only posts listings of what others do, such as events. Both requests are within
   `DAILY_TOKEN_BUDGET`, recorded in `edition_runs` under `<topic>:people`.

The page doesn't say who wants to be contacted. Nothing on it means that they do.

Changing what a topic wants, looks for or avoids clears its list, and the next run starts over. People you
saved or dismissed stay as you left them. Someone you unsave or bring back after such a change is judged again before they are listed.

Someone who doesn't match is looked at again after 30 days at the earliest. If a
post behind a suggestion is deleted or turns out to be someone else's, the person
isn't shown until a later run judges them again.
Accounts that ask not to be shown outside Bluesky, or that Bluesky labels as adult
content, are left out. Each run checks this again for everyone listed, and someone
whose account Bluesky hasn't confirmed for 3 days isn't shown until it does. Profile
text goes to the ranking model's provider with the posts, and isn't stored.

## Editions in a feed reader

A topic's edit page can turn on an RSS feed of its last 7 editions. It is off until
you do. Feed readers can't sign in, so the feed has a long, unguessable address
instead: **anyone who has the address can read it**. Making a new address, turning
the feed off or removing the topic ends the old one, but posts that a feed reader has already fetched stay there. Some
online readers also show a feed's address to their other users.

The feed holds less than the pages. It leaves out why a post was picked, since that can
give away your profile, and posts from feeds whose address looks private,
which is a guess: if a topic has a paid feed, read its RSS feed yourself before you share the address. Bluesky posts
are only links, because their authors may not want them shown elsewhere.

Cloudflare Access has to let these addresses through, once:

1. Under **Zero Trust > Access controls > Applications**, edit the reader's application.
2. Under **Destinations > Public path overrides**, select **Manage public paths**.
3. Add the pattern `/feeds/*` for the reader's hostname, select **Apply**, then **Save**.
4. In a private window, check that the address of a feed opens and that `/` still asks you to sign in.

Until then every feed address shows the Access login.

## The public board

At `/board`, people can post their topics for anyone to read, also without an account. It exists where the reader has a
[login](#login) and `CONTACT_EMAIL` is set. The code is `board.py`, `board_check.py` and `board_page.py`.

- **Post** a topic from its edit page. It needs an edition first, and no feed that looks private. The page shows what others
  will see: the topic's own words and sources, a display name, and the last 7 editions with the model's notes. The notes are
  written with the poster's profile, so the page warns those who have one. Posts from private-looking feeds are left out, and a Bluesky post is only a link with the
  model's note, which can say what the post is about.
- **Subscribe** to follow the poster's edition. It's in the Editions menu and adds no model use. The free plan has 10 subscriptions
  and the paid plan 50, apart from the topics of one's own. When a paid plan ends, the ones over 10 stay. Only the poster's likes and **Not for me** answers shape the edition. Subscribers aren't offered those buttons, and the board doesn't show the poster's answers to anyone.
- **Make my own copy** opens the topic form filled in. The copy takes up a topic, is ranked for whoever made it, and has no tie to the original.
- **Find** topics by category, most subscribed first or newest, or by searching names and descriptions.

A model checks every topic, with its display name and latest posts, before it goes up, out of the poster's own daily allowance. It also picks the category. Ordinary topics go up at once. What it doubts waits at `/board/review`, which only the owner sees. The board
shows them a count, but nothing is emailed. If the model can't answer, nothing is posted.

The board shows a topic as it was last checked. An edited one is checked again in the next build, before that edition is made, and
if it doesn't pass or can't be checked it leaves the board. One that couldn't be checked is tried again the next time.

Anyone with an account can report a topic, once. Reports from 3 people hide it until the owner decides. The owner can also refuse a topic, which
then can't be posted again, or block its poster, and can take both back.

Taking a topic down, or removing it, ends its page at once. Its subscribers can still copy it for 30 days, unless the poster
switches that off, people had reported it, or the topic itself was deleted for good before that. They get the last version that was on the board. Deleting the account takes everything off, copies in others' accounts excepted.

Agents can't post, subscribe or read the board.

### Starter topics

`reader_core/starters.py` holds the app's own topics, for a general audience. The owner looks them over at `/board/starters`, linked from the board, and puts them up there,
one by one or all at once. None is on the board before that. They belong to an account of their own that nobody can sign in to (`HOUSE` in `limits.py`), so the owner's profile and likes
have no part in them, and they aren't in the owner's menu. That account has the paid plan's limits, so the starter topics don't draw on
what free accounts share, and they come on top of it and of `DAILY_TOKEN_BUDGET`: at most the paid plan's daily allowance, but far less in practice.

After a topic in that file changes, the page offers to update the one on the board. Taking one off stops its editions too.

## Connect an agent

With a [login](#login), `/your-ai` tells people how, whether they are signed in or not (`reader_core/your_ai_page.py`). The home page, the about page and
**Settings > Connect your AI** link to it, and so does a hint under the editions of an account's first day. It has steps only for assistants that somebody has
really connected: add one there after trying it.

An agent that speaks [MCP](https://modelcontextprotocol.io/), such as Claude, can use the reader at
`https://agi.agenticpossible.com/mcp`. It can:

- **Read** topics and their sources, editions, saved posts, suggested feeds and people, and your profile.
- **Like or save** a post, or say why it was [not for you](#not-for-me), and take that back.
- **Change** topics (create and edit), your profile, and suggested feeds and people (add, save or dismiss).
- **Build** today's edition of a topic that doesn't have one yet.

Removing a topic, turning on its public RSS feed, marking a feed as a favorite and deciding on changes proposed from your
feedback stay on the site. The tools are in `spike/worker/src/reader_core/agent_tools.py`, and `mcp.py` next to it holds the protocol.

Everything under Change and Build is listed on **Changes by agents**, linked from Topics and Profile, with an Undo button.
Undo leaves alone what you changed since, or says what is in the way. A created topic goes to Removed, from where you
can bring it back. Of two agent edits to the same thing, undo the later one first. A build can't be undone. The daily run clears
changes after 90 days.

Agents can make 50 changes a day (UTC), of which at most 5 new topics and 5 builds, because those cost money: a new
topic is built every day from then on. An undo gives nothing back. `DAILY_TOKEN_BUDGET` still caps what all runs together use.
The numbers are in `agent_log.py`.

When the free plan is what stops an agent (3 topics, builds, a paused topic, or the AI allowance), its answer says so, with the price and a link to `/plan`.
It says nothing about paying to someone whom that wouldn't help.

What an agent reads goes to the company that runs its model, your profile included. Addresses of feeds that look
private are cut down to the site's name, and the secret addresses of edition feeds are never given.

Posts are written by strangers, and one could try to give your agent orders. The reader tells agents to treat posts as
content only and to change only what you asked for, but nothing can enforce that. A fooled agent could make any of the changes
above, within the day's limits, and repeat what it read. It could also try to send what it read to a site, by adding a feed
whose address holds that text, which the next build would fetch. So an agent can't add an address of its own that is over 200 characters
or looks like it holds a key, but a few words would still fit. They would also fit in a Bluesky search, which goes to Bluesky.
The list of changes shows both. If an agent copies something from your profile into a topic, that stays in the list too. If your agent asks before it changes something, read what it is about to do. What it can do with its other tools is up to that agent, so be careful with one that can also send messages or browse.

With a [login](#login) of the reader's own, agents sign in through that, and there is nothing to turn on. They can't connect while
Cloudflare Access asks for a sign-in as well. Add the address to the agent as in step 4 below.

Without one, agents sign in through Cloudflare Access. Turn that on once:

1. Under **Zero Trust > Access controls > Applications**, edit the reader's application.
2. Under **Advanced settings**, turn on **Managed OAuth**.
3. In its settings, allow the agents you use. **Allow localhost clients** and **Allow loopback clients** cover ones on
   your own computer, such as Claude Code. One that runs elsewhere needs its address under **Allowed redirect URIs**.
4. Select **Save**. Then add the address to the agent. In Claude Code:
   `claude mcp add --transport http reader https://agi.agenticpossible.com/mcp`, then `/mcp` to sign in.
5. Check that the site still opens in a browser, and that a private window still gets the Access login.

That sign-in is the one for the pages, so the token an agent gets from Access is good for the whole site, not only for `/mcp`. Connect only
agents you trust with that: it could also use the pages, where these limits and the list don't apply. Managed OAuth is a beta feature of Cloudflare.

## Who can read it

That depends on whether the reader has a [login](#login) of its own, as `agi.agenticpossible.com` does.

**With a login,** the pages open for whoever it signed in, each with their own account, and Access isn't asked. If Access is
in front as well, people pass both. Without a sign-in there are only the [public pages](#the-public-pages), the pages for signing up and in, `/feeds/<secret>`,
`/your-ai`, `/fonts/`, `/health` and `/stripe/webhook`, which checks Stripe's signature.

**Without one,** the pages require `ctx.access`, which the Workers runtime sets only on requests
that Cloudflare Access signed in. Headers can't fake it. If Access is ever
removed, the pages return 403. Only `/feeds/<secret>`, `/health`, `/about`, `/privacy` and `/fonts/` work without it.
The rest of this section is about such a reader, except where it says otherwise.

A new reader is tied to the Access application that signs in its first visitor, who confirms it on the
first-run page. The choice is kept in the `setup` table and made only once. Setting `ACCESS_AUD` replaces it.
`agi.agenticpossible.com` sets it too. With its login on, that only decides who can claim the owner's account.

`ACCESS_AUD` holds the Access application's audience tag (**Zero Trust >
Access controls > Applications > the application > Application Audience tag**).
Signing in to a different application isn't enough, and the pages return 403
while there is neither. The tag isn't a secret: it appears in the login page's address.

With or without a login, liking, saving, commenting, editing topics or the profile, and deciding on suggested feeds or people also require the browser's `Origin` header to name this site,
so another site can't submit a form on your behalf. `/mcp` refuses other sites too, and takes only JSON, which a form can't send. This relies on the
`Referrer-Policy: same-origin` header: with `no-referrer`, browsers blank the
`Origin` and every change is refused. When the
Access sign-in has expired, the browser blocks a form's redirect to the login page. The page then
says so: sign in from the link it shows, then press the button again. What you typed stays.
Firefox doesn't block it and goes to the login page, so there what you typed can be lost.

Signing in does not open the `/spike/*` routes, which still need the admin token.

### The public pages

`/about` says what the app is and `/privacy` is its privacy policy. Google asks for both before its sign-in can be used by
everyone. They show nothing personal and don't touch the database. They exist only while `CONTACT_EMAIL` is set in the
Worker's settings, since the policy tells people where to write.

Where people have a [login](#login) of their own, `/` is a home page for whoever isn't signed in (`reader_core/home_page.py`), also
only with `CONTACT_EMAIL`. Signed in, it opens the first topic's edition. The home page follows the switch for signing up, and lists the free
and paid plans once [Stripe is set up](#the-paid-plan). Its sample edition is made up, and says so.

The text is in `reader_core/public_pages.py` and says what the code does, so a change to what is stored, sent or kept has to change it too.

`/about` and the foot of the public pages link to the source code: `SOURCE_URL` in `reader_core/web_app.py`. If you publish a changed copy, put its address there.

While Cloudflare Access is in front, let them through as for [feeds](#editions-in-a-feed-reader): add the patterns `/about`,
`/privacy` and `/fonts/*` under **Public path overrides**. Without the last one they show in the system's own font. Then check in a private window that both open and that `/` still asks you to sign in.

## Accounts

Everything personal belongs to an account: topics and all that hangs on them (editions, likes, **Not for me** answers, suggestions,
people, proposed changes, the RSS link), saved posts, the profile, and the list of changes by agents.
`EditionStore` is made for one account, and another account's topic is to it as one that doesn't exist.
Only `Deployment` looks across accounts, for the daily run and to find the topic behind an RSS link.

Without a login of its own, the reader can't tell people apart: everyone Cloudflare Access lets in shares one
account, `owner`, which also has everything from before there were accounts. With one (below), each person has an
account. `require_reader` and `require_agent` in `entry.py` are the only places that decide whose reader a request is about.

What accounts share:

- **The text of posts**, since others published it. A post can be saved only if it came up in one of the account's own topics.
- **Which search or feed last found a post.** If two topics find the same Bluesky post by different
  searches, only the latest counts, so the post can drop out of what the other one keeps for later
  editions. This was already so between topics.

The previous Worker also runs on the new tables, so a deploy can be rolled back. That holds only while `owner` is the
only account, because that Worker would show everyone everything.
For the same reason, let builds that began under it finish before adding a second account.

### Limits

`reader_core/limits.py` holds the usual numbers, and a site can set its own in `LIMITS`. The owner has none of these limits, and the owner's topics have their own
allowance, `DAILY_TOKEN_BUDGET`, which nobody else can use up. Everyone else has a limit on topics at once (3 free, 50 with the
[paid plan](#the-paid-plan)), and per UTC day on model tokens, editions asked for by hand, topics drafted from a sentence, web searches
while drafting, and new posts stored. All free accounts together have a total for each as well, so there is a most that they can cost in a
day, however many people sign up. Beyond it, free topics still get editions, but without the model's ranking.
Web searches happen only for drafts. Once they are used up, drafts go on without them.
The daily run builds the owner's topics first, then starts the other accounts, those with the paid plan first and otherwise in a different order each day.
An account that has used up its tokens still gets editions, but without the model's ranking. One that has stored too much gets
them from posts that were there already, and the edition's notes say so.

**The daily run** builds the owner's topics itself, and starts a run of its own for each other account, 20 a minute. So one
account's slow feeds or failures don't hold up another's. Each account gets one such run a day, even if the daily run is started twice.

**What is cleared up**, once a day (`reader_core/upkeep.py`, and `tidy` in `spike/login/src/auth.js`): posts that no feed or search
has given for 60 days and that nobody was shown, saved or liked, removed topics (above), sign-ups whose link nobody opened for 7 days, agents that registered
over 7 days ago and that nobody has said yes to, and sign-ins and tokens that have run out. Posts scored for one of the owner's topics stay.

**Pages and feeds from strangers** are read only up to 5 MB, and tags of over 20,000 characters are left out,
because the parser can need 200 times their size in memory (`BoundedParser` in `text.py`).
The Worker can't reach itself around Cloudflare's front door either (`global_fetch_strictly_public`), so a feed address that points back at the site gets no further than any visitor.

An account can have more topics than its limit, when a paid plan ends or a limit is lowered. The first ones added go on, and the others are
paused: they stay as they are, but get no editions until there is room for them.

To give an account other limits, whichever plan it has, add a row. NULL keeps the usual one:

```sh
npx wrangler d1 execute DB --remote --config wrangler.agenticpossible.jsonc --command \
  "INSERT INTO account_limits (account, topics, tokens) SELECT id, 10, 300000 FROM login_user WHERE email = 'ann@example.com' ON CONFLICT (account) DO UPDATE SET topics = excluded.topics, tokens = excluded.tokens"
```

### The paid plan

$4 a month or $40 a year for up to 50 topics. It works once Stripe's two secrets and two prices are set and there is a [login](#login). At `agi.agenticpossible.com` it
has been on since December 28, 2026, when a first real payment and its cancellation both went through. Without that setup, nothing is sold, and the only way to the paid plan is a [code](#codes-for-the-paid-plan).

People pay, change and cancel on Stripe's pages, so card details never come here. With `STRIPE_MANAGED_PAYMENTS` set to `on`, Stripe is also the seller
(Managed Payments): it works out, collects and files sales tax, and buyers see the name Link.

`reader_core/billing.py` does the talking. Stripe keeps the subscriptions, and the table `billing` only holds what it last said about each account. It is asked
again when someone comes back from its pages, when it sends a message, and in the daily run in case a message got lost: 300 customers a day, the ones unchecked for longest first. What a message says is
never used, only whose subscription it is about.

- **Cancelled:** the plan goes on until the end of the time paid for. Then extra topics are paused.
- **A failed payment:** the plan goes on while Stripe tries again, for 30 days at most, and the plan page says so.
- **Paused** in Stripe: they are on the free plan until it goes on, and can't start a second subscription or use a code meanwhile.
- **Deleting an account** first has Stripe delete the customer, which ends the subscription. If that fails, nothing is deleted, or the person would go on paying.
- **Two pages to pay on:** opening a second one closes the first, so that nobody pays on both.
- **To stop selling,** take out the price IDs but leave the two secrets. People who paid can then still change or cancel.
- **An account with a number of topics set by hand** (above) isn't offered the plan, since it wouldn't change that number.

To switch it on for another site, first with Stripe's test mode (a sandbox), then once more for real:

1. In Stripe, turn on [Managed Payments](https://dashboard.stripe.com/settings/managed-payments). Stripe reviews the account first.
2. Add one product with the tax code *Software as a service (SaaS), personal use* (`txcd_10103000`) and two recurring prices in US dollars: $4 every month and $40 every year. They have to match
   `PAID_PRICES` in `limits.py`, or the buttons refuse to go on. Put the IDs of the prices (`price_...`) into `wrangler.agenticpossible.jsonc`. They aren't secret.
3. Under **Settings > Billing > Customer portal**, let customers cancel at the end of the period, change their card, and switch between the two prices. Leave its login link on: step 4 needs it.
4. Under **Settings > Payments > Checkout**, limit customers to one subscription. The reader checks that too.
5. Under **Settings > Billing > Subscriptions and emails**, have Stripe cancel the subscription when all retries of a payment failed, and when a payment is disputed.
   Left past due, it would go on asking for money after the reader has ended the plan.
6. Under **Developers > Webhooks**, add `https://agi.agenticpossible.com/stripe/webhook` with the events `customer.subscription.created`, `.updated`, `.deleted`, `.paused` and `.resumed`.
   While Cloudflare Access is in front, let `/stripe/webhook` through under **Public path overrides**. The reader checks Stripe's signature.
7. Set the secrets, then [deploy](#deploy):

   ```sh
   cd spike/worker
   npx wrangler secret put STRIPE_SECRET_KEY --config wrangler.agenticpossible.jsonc
   npx wrangler secret put STRIPE_WEBHOOK_SECRET --config wrangler.agenticpossible.jsonc   # of the address in step 6
   ```

   A restricted key is enough: write access to Customers, Checkout Sessions and Customer portal, and read access to Subscriptions and Prices.
8. Pay with an account that isn't the owner's, which has no plan. In test mode, the card 4242 4242 4242 4242 works. Try too: a second page to pay on while the first is open, cancelling, and deleting the account.

Test mode and the real one have different keys, prices, webhook secrets and customers. After changing over, the first check of each customer finds that the other mode doesn't know them, and they are on the free plan again.

### Codes for the paid plan

The owner can give someone the paid plan without payment, under **Settings > Account > Codes for the paid plan**. Each code is for one person and lasts for good. They
enter it under **Settings > Account > Plan**. This has nothing to do with Stripe (`reader_core/codes.py`), so it works before anything is sold, and nobody enters a card.

- **Taking a code back** ends the plan of whoever used it. Their extra topics are then paused, like when a paid plan ends.
- **Someone with a subscription** has to cancel first, and can use the code once the paid time is over.
- **Deleting the account** doesn't free its code for someone else.
- **What it can cost:** at most what a paid account can use.

## Login

People sign up with an email address and a password, or continue with Google or GitHub. The switch is the `LOGIN` binding of
the reader's Worker, which `agi.agenticpossible.com` has had since December 28, 2026. Without the binding, nothing here applies and Cloudflare Access decides
who gets in.

[Better Auth](https://better-auth.com) does the work, in a small Worker of its own (`spike/login`), because it is
JavaScript. That Worker has no address: only the reader can call it. Its tables, `login_*`, are in the reader's
database, with migrations of their own. The pages are the reader's (`login_pages.py`), and `login.py` does the talking.

- **The link in an email is the only way to set a password**, for a new account and for a lost one. So nobody can sign up with someone else's address and know the password. The link works for an hour. A provider that hasn't confirmed the address can't be used.
- **The same address is the same account**, whichever way someone signs in, once both sides have confirmed it.
- **Signing up never says that an address has an account.** Its owner gets an email instead.
- **A new password** signs out every browser, disconnects every agent, unlinks Google and GitHub and ends the links in other emails. Google and GitHub link themselves again at the next sign-in, if the address is the same.
- **A sign-in lasts** 30 days from the last visit.
- **Tries are limited per internet address**, for signing in, signing up and asking for a new password. So are the emails that one person gets, and all login emails in a day. The usual numbers are in `spike/login/src/auth.js`, and `LIMITS` sets others.
- **Wrong passwords are limited per account too**, wherever they come from. A right one doesn't count. After that, a browser that has been in the account before still has tries of its own, by a cookie. Any other has to wait, use Google or GitHub, or choose a new password: the link in the email counts as having been in.
- **A check for bots** ([Cloudflare Turnstile](https://developers.cloudflare.com/turnstile/)) is on the two forms that send emails, signing up and asking for a new password, once it has its keys. Without them there is none. If Turnstile can't be reached, those forms don't work, and signing in still does. First sign-ins with Google and GitHub are left to their own checks.
- **The owner can close signing up** under **Settings > Account**, from any device and at once. That stops every way to get a new account, also a first sign-in with Google or GitHub. Whoever has an account can still sign in and choose a new password.
- **Anyone but the owner can delete their account** under **Settings > Account**, by typing its email address. Everything in it goes at once, with the login and the agents' access. Only what it used that day stays counted, without a name, so that signing up again doesn't get around the limits for everyone together. What a request that had already begun writes afterwards goes with the next daily run.
- **If the login's Worker fails**, nobody gets in.

**Agents** sign in through the login too. The reader answers `/mcp` without a token by saying where to get one, the agent
registers itself, and its person signs in and says yes. Anyone can register an agent under any name, so that page
also says where the answer can go: one yes is for every address the agent registered. Addresses that programs could read in different ways are refused. A browser's cookie never opens `/mcp`. Disconnecting an agent under **Settings >
Account** shuts it out at once.

**The owner's account** goes to one login, once: whoever opens **Settings > Account** and presses **They're mine**. The button
shows only to someone who came in through Access and has no topics yet, so do this while Access is still in front, and before you let anyone else through it: until then, whoever comes through first can press it.
From then on the reader needs its login. If the `LOGIN` binding gets lost in a deploy, nobody gets in, rather than everyone whom Access lets in having the owner's account.

### Switch it on

These steps are done for `agi.agenticpossible.com`. They are here for another site, or to set it up again.

Anyone who can reach the site can then sign up, and everyone's topics cost money, up to the [limits](#limits). Access in front keeps that to the people it lets in.
While both are on, agents can't connect: Access and the login each want their own token on `/mcp`.

1. **Google.** In the [Google Cloud console](https://console.cloud.google.com/auth/clients), make an OAuth client of the type
   **Web application**, for an external app that asks only for name and email. Its redirect address is `https://agi.agenticpossible.com/api/auth/callback/google`.
2. **GitHub.** Under [Developer settings > OAuth Apps](https://github.com/settings/developers), make an app
   with the callback address `https://agi.agenticpossible.com/api/auth/callback/github`.
3. **Email.** In Cloudflare, open **Compute > Email Service > Email Sending**, select **Onboard Domain** and add `mail.agenticpossible.com`,
   which `MAIL_FROM` in `spike/login/wrangler.agenticpossible.jsonc` sends from. A subdomain, because Cloudflare may add a strict DMARC rule for the name you give, and that could affect other email from the main domain.
4. **The check for bots.** In Cloudflare, open **Turnstile**, select **Add widget**, add the hostname `agi.agenticpossible.com` and choose the mode **Managed**.
   Put the site key, which is public, under `vars` in the same file. The secret key goes in with the next step. An answer to the check counts only if it was given on the host in `BASE_URL`.
5. **The login's Worker.** Wrangler asks for each secret, and none of them belongs in a file that is committed. Leave out a provider and its button isn't shown.

   ```sh
   cd spike/login
   npm ci
   npm run deploy:agenticpossible   # its tables, then the Worker
   openssl rand -base64 32 | npx wrangler secret put AUTH_SECRET --config wrangler.agenticpossible.jsonc
   npx wrangler secret put GOOGLE_CLIENT_ID --config wrangler.agenticpossible.jsonc   # and GOOGLE_CLIENT_SECRET, GITHUB_CLIENT_ID, GITHUB_CLIENT_SECRET, TURNSTILE_SECRET_KEY
   ```

6. **The reader.** Add this to `spike/worker/wrangler.agenticpossible.jsonc`, then [deploy](#deploy) it:

   ```jsonc
   "services": [{ "binding": "LOGIN", "service": "reader-login" }],
   ```

7. **Your account.** Sign up on the site, choose a password by the link in the email, sign in, then press **They're mine** under **Settings > Account**.

To switch it off again, take the binding out, deploy, and let Access decide again with `npx wrangler d1 execute DB --remote --config wrangler.agenticpossible.jsonc --command "DELETE FROM owner_login"` in `spike/worker`. Do that only while Access is in front and lets in nobody but you, because
everyone it lets in then has the owner's account. What others added stays in the database and goes on being built.

Changing `AUTH_SECRET` signs everyone out, and agents have to connect again. The keys that sign their tokens are encrypted with it, so clear those and what agents were given:

```sh
cd spike/login && npx wrangler d1 execute DB --remote --config wrangler.agenticpossible.jsonc --command "DELETE FROM login_jwks; DELETE FROM login_oauth_refresh_token; DELETE FROM login_oauth_consent"
```

### Work on it

`spike/worker/tests/test_login.py` runs the real login, with Google and GitHub played by `spike/login/test/serve.js`. It needs
`npm ci` in `spike/login`, and is skipped without. After an update of Better Auth, it says if the tables have to change: `npm run -s schema` prints what they should be.

## Install it as an app

Open the site in Chrome on Android, sign in, then choose **Add to Home screen**
(or **Install app**) from the menu. It opens in its own window and shares
Chrome's sign-in. When that expires, the sign-in page appears inside the app.

- The browser asks for `/manifest.webmanifest` with the Access cookie, so
  nothing needs to be made public. The page's `crossorigin="use-credentials"` does that.
- The icons are inside the manifest (`reader_core/web_app.py`), because Chrome on
  Android fetches icon files without cookies while installing and would get the login page.
- There is no service worker, so nothing is kept for reading offline.

## Move to another address

`SITE_HOST` names the address the site is at. Every other hostname of the Worker then sends browsers there. It goes
on serving `/mcp`, because agents lose their token in a redirect, `/feeds/*`, because not every feed reader follows one, and `/health`.
`ag.agenticpossible.com` is such an old address. To move again, in this order:

1. **Access.** Add the new hostname to the same Access application, so `ACCESS_AUD` stays as it is. Under **Destinations**, add it as a public hostname,
   and make the same paths public for it as for the old one. An agent that has connected can use its token at both.
2. **The hostname.** Add it to the Worker in the dashboard (**Settings > Domains & Routes > Add > Custom Domain**), which refuses a name that has a DNS record already.
   A deploy outside a terminal, such as by an agent, replaces that record without asking. Wait until the new address opens, and check in a private window that it asks for a sign-in.
3. **The code.** Put the new hostname in `SITE_HOST` and first in `routes`, keep the old one in `routes`, and change `BASE_URL` in `spike/login/wrangler.agenticpossible.jsonc`. Then [deploy](#deploy).
   To go back, undo these three changes and deploy: browsers don't remember the redirect.

With a [login](#login) of the reader's own, also deploy its Worker, and change the address at Google, GitHub and wherever else it is registered. The same goes for moving back.
Everyone has to sign in again, and agents have to be connected again at the new address. So move before switching the login on, if you can.

An installed app stays at the old address. Remove it and install it from the new one.

## Try it without deploying

With `spike/worker/.dev.vars` filled in:

```sh
cd spike/worker/src
uv run python -m reader_core.edition_cli --out /tmp/reader
```

This fetches and ranks for real, then writes one HTML page per feed. Add
`--day 2026-12-24` to see what the next day's edition would hold.

## Deploy

This is for `agi.agenticpossible.com`, whose settings are in `wrangler.agenticpossible.jsonc`. That file isn't in the public repository. Anyone else
follows the [setup guide](../spike/worker/README.md), which uses `wrangler.jsonc`. The settings the two share
have to be changed in both, and a test checks that they are.

`ACCESS_AUD` is set under `vars`. Change it there if the Access application is ever recreated.

```sh
cd spike/worker
npm install
npx wrangler d1 migrations apply DB --remote --config wrangler.agenticpossible.jsonc   # new tables; run before the deploy
uv run pywrangler deploy --config wrangler.agenticpossible.jsonc
npx wrangler workflows trigger edition-spike '{}'        # first editions, instead of waiting for 11:00 UTC
```

Without `--config`, a deploy uses `wrangler.jsonc`, which names a different Worker and no real database, so it can't replace the site.

If something changed in `spike/login`, deploy that Worker first: `npm run deploy:agenticpossible` there applies its own migrations too.

Then sign in at the hostname and check that the page loads. A private window should get the home page, or the Access login if Access
asks for a sign-in. Don't deploy or roll back to a version without the `LOGIN` binding: the owner's account belongs to a login, so nobody could get in.

## Tests

```sh
cd spike/worker && uv run pytest -q    # the Workers runtime is faked
```
