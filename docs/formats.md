# The shared formats

The app is a handful of parts that pass five kinds of data to each other. These
formats are the stable part. Anything that reads and writes them can be replaced
without touching the rest: a source, the ranker, the pages.

Nothing here is promised to anyone else. Topics can leave the app as files, and
editions as an RSS feed at a [secret address](editions.md#editions-in-a-feed-reader).
People can also post topics on the [public board](editions.md#the-public-board).

| Format | What it is | Written by | Read by | Version |
| --- | --- | --- | --- | --- |
| **Topic** | What to look for, and where | Topic form, sentence drafts, accepted changes, suggested feeds | Every step of the daily build | 2 |
| **Post** | One original post, in its author's words | Sources (RSS, Bluesky) | Storage, and the ranker from there | 1 |
| **Score** | How well a post fits a topic, why, and which model and prompt said so | Ranker | Publishing, feed suggestions | 1 |
| **Edition** | One topic's posts for one day, in order | Publishing | Pages | 1 |
| **Topic change** | One line to add to or take out of a topic, and what you decided | Feedback in your own words | Changes page, topic | 1 |

A post here is what a source hands over. The `posts` table keeps it in a flatter
form: plain text up to 2,000 characters, with the author's name and best link. The other four are
described as they are stored, column by column. An edition is put together from two
tables: its row in `editions`, with `notes` read from JSON text, and its rows from
`edition_items` as `items`, by rank. The pages show an edition together with its posts.

Every field is in [`formats.schema.json`](formats.schema.json), which is
generated from `spike/worker/src/reader_core/formats.py`. A test fails when the code
and that file differ, so a format can't change by accident.

## Rules

- **Posts keep the author's words.** A source may drop markup but never rewrites
  or summarizes.
- **A topic never holds the profile.** What you say about yourself is stored
  apart, and is left out whenever a topic is saved.
- **A published edition keeps its posts and their order.** The text of a post can
  still change: it follows the author's later edits, and goes when a Bluesky post
  is deleted.
- **A score says where it came from.** `model` is the model that was asked.
  `prompt` identifies everything else about the request except the topic, the profile,
  your likes, your "Not for me" answers and the posts: instructions, layout, limits and settings. It changes by itself
  when they do. To see the wording, run `git log -S <id>`: a test
  holds the current ID, so the history has every one. Scores from before this was
  recorded have both empty.

A post keeps its first score for as long as the topic's wants and the profile stay
the same. Changing the model or the prompt doesn't rank it again; the two fields
only let you tell the scores apart.

## Sources

A topic has one list of sources. Each has a `type`, a `value` (a feed address, or
words to search for) and whether it is a `favorite`. What a type means is written in
one file, as a `SourceType`: how to fetch it, its box in the topic form, how a line
is checked, and which stored posts belong to it. The daily build, the form and the
database only use that description.

To add a type:

1. Write a file like `spike/worker/src/reader_core/rss.py`, with an adapter that returns
   posts and a `SourceType` that describes it. `source_type.py` explains each part.
2. Add it to the list in `sources.py`.

It then has a box in the topic form, is fetched every day, and its posts are ranked
with the others. If it needs a key, add that as a secret of the Worker; the adapter
gets it by name. A source of a type the app doesn't have is kept in its topic and
skipped.

Some parts still know about RSS or Bluesky by name: drafts from a sentence suggest only feeds and Bluesky searches,
changes from your own words only suggest Bluesky searches, suggested feeds are always RSS, and
the People page only looks up accounts on Bluesky. The favorites box is only for feeds.

## Topics as files

A topic's edit page offers two downloads. The **topic file** is the topic format above,
as JSON. **OPML** holds only its feeds, which other feed readers can open. **Add a topic**
opens either kind, from here or from elsewhere, in the topic form; nothing is saved until
you add it. Older topic files open too, and ones from a newer version are refused.

The files never hold your profile. They do hold the topic in your own words and the full
address of each feed, which for a paid or private feed can include your key to it. The
edit page lists feeds that look like that. An opened topic gets a new ID, and settings that
aren't in the form, like the edition size, are not taken over.

## Changing a format

Adding an optional field is fine as it is. Raise the version in `formats.py` (for
a topic, `TOPIC_VERSION` in `feeds.py`) when something that reads the old shape
would break: a field removed, renamed or given another meaning. The same change
has to say what happens to data already stored.

A topic is saved as one piece of JSON, so it carries its own `version`. The
others are stored in columns, and a migration in `spike/worker/migrations/`
changes them all at once.

Topics from version 1, which had a separate list for each source type, are turned into
version 2 whenever they are read, and saved that way the next time they are edited.
A Worker from before version 2 can't read a topic edited since. So before
going back to one, turn those topics back into version 1 or restore the database.

Then write the new shape down:

```sh
cd spike/worker/src
uv run python -m reader_core.formats > ../../../docs/formats.schema.json
```
