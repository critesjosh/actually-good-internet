# Actually Good Internet

A few posts worth reading, then you're done.

You describe a topic in a sentence. Once a day, the app looks through blogs, newsletters, Bluesky and other
public sources, and an AI model picks up to 15 original posts that fit, with a line on why each is there.
It never rewrites or summarizes them. It can also suggest feeds and people, and be used by AI agents over MCP.

It runs at [agi.agenticpossible.com](https://agi.agenticpossible.com). The free plan has up to 3 topics, and the paid one up to 50
for $4 a month or $40 a year. Anyone can sign up. [What is switched on](docs/editions.md#what-is-switched-on) lists the state of each part.

## How it works now

- [`docs/editions.md`](docs/editions.md): the site, how editions are built, accounts, limits, payments, the login, and deploying
- [`docs/formats.md`](docs/formats.md): the formats the parts share, and how to add a type of source

## The code

- [`spike/worker/`](spike/worker/): the whole app, a Cloudflare Python Worker. To run your own, follow its [setup guide](spike/worker/README.md)
- [`spike/login/`](spike/login/): the login, a small Worker of its own. Your own copy doesn't need it
- [`fixtures/eval/`](fixtures/eval/): a small test set for the ranking

## License

[MIT](LICENSE). The fonts have [licenses of their own](spike/worker/licenses/).
