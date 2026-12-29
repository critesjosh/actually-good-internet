"""The app's own topics for the public board, so that someone new has something to read before their first edition is built.

They belong to an account that nobody can sign in to (limits.HOUSE). So they are ranked without anyone's profile or likes, and what
they use counts neither as the owner's nor against what free accounts share. Nothing here is on the board until the owner puts it there.
They are for anyone, so keep them varied and everyday.
"""

from __future__ import annotations

from dataclasses import dataclass

from .board import Board
from .feeds import FeedSpec, Source
from .limits import HOUSE
from .store import Database, EditionStore, now_iso
from .topic_form import version_of
from .web_app import APP_NAME


@dataclass(frozen=True)
class Starter:
    category: str  # one of board_check.CATEGORIES
    topic: FeedSpec


async def states(db: Database) -> dict[str, tuple[str, str]]:
    """By topic: "on", "old" if the version on the board is another one, "off", or "refused" if the owner took it off in the review; and the ID of its post if it is on."""
    board, out = Board(db), {}
    for s in STARTERS:
        post = await board.of_topic(HOUSE, s.topic.id)
        if post and post.live:
            out[s.topic.id] = ("on" if post.topic and version_of(post.topic) == version_of(s.topic) else "old", post.id)
        else:
            out[s.topic.id] = ("refused" if post and post.state == "refused" else "off", "")
    return out


async def put_up(db: Database, starter: Starter) -> bool:
    """Put a topic on the board as it is here, or bring it up to date. The owner pressing the button stands in for the model's check. Returns whether it is there now."""
    store, board, topic = EditionStore(db, HOUSE), Board(db), starter.topic
    if (post := await board.of_topic(HOUSE, topic.id)) and post.state == "refused":
        return False
    # The paid plan, which has room for them all. As a code that isn't in the list of codes, so nobody can use it or take it back.
    await db.run("INSERT OR IGNORE INTO plan_code_uses (code, account, until, used_at) VALUES (?, ?, NULL, ?)", HOUSE, HOUSE, now_iso())
    if not await board.set_name(HOUSE, APP_NAME):
        return False
    if any(t.id == topic.id for t in await store.topics(removed=True)):
        await store.set_topic_removed(topic.id, False)
    if not await store.update_topic(topic):
        await store.add_topic(topic)
    return await board.put(HOUSE, topic, True, starter.category, "") == "live"


async def take_down(db: Database, starter: Starter) -> None:
    """Take a topic off the board and stop its editions. Its subscribers can still copy it for a while."""
    await EditionStore(db, HOUSE).set_topic_removed(starter.topic.id, True)


def _starter(category: str, topic_id: str, name: str, intention: str, focus: list[str], avoid: list[str], searches: list[str], feeds: list[str]) -> Starter:
    sources = [Source(type="rss", value=u) for u in feeds] + [Source(type="bluesky", value=q) for q in searches]
    return Starter(category, FeedSpec(id=f"starter-{topic_id}", name=name, intention=intention, focus=focus, deprioritize=avoid, sources=sources))


# Feeds were tried with the app's own parser in December 2026: each loaded and had posts from the last months, most from the last days.
STARTERS: list[Starter] = [
    _starter(
        "home", "cooking", "Home cooking", "Simple recipes and cooking techniques for weeknight dinners at home",
        ["quick dinners", "basic techniques explained", "cooking with what is in season", "cheap ingredients used well"], ["product ads", "restaurant news", "fad diets"],
        ["weeknight dinner recipe", "home cooking"],
        ["https://www.budgetbytes.com/feed/", "https://cookieandkate.com/feed/", "https://www.recipetineats.com/feed/", "https://feeds.npr.org/1053/rss.xml"],
    ),
    _starter(
        "home", "gardening", "Gardening", "Growing vegetables, herbs and flowers in a small garden or on a balcony",
        ["what to do this month", "growing from seed", "healthy soil and compost", "plant problems and how to fix them"], ["product ads", "garden center sales"],
        ["vegetable garden", "growing tomatoes"],
        ["https://savvygardening.com/feed/", "https://www.gardenbetty.com/feed/", "https://www.tenthacrefarm.com/feed/", "https://deepgreenpermaculture.com/feed/"],
    ),
    _starter(
        "science", "space", "Space", "New discoveries in astronomy and space exploration, explained for non-scientists",
        ["new findings and what they mean", "missions under way", "what to see in the night sky", "striking images with an explanation"], ["space company stock news", "UFO claims"],
        ["astronomy", "space telescope"],
        ["https://www.universetoday.com/feed", "https://www.planetary.org/rss/articles", "https://www.nasa.gov/feed/", "https://skyandtelescope.org/astronomy-news/feed/", "https://earthsky.org/feed/"],
    ),
    _starter(
        "ideas", "history", "History", "Well-told stories from history, from any place or period",
        ["everyday life in the past", "little-known people and events", "new finds and what they change", "how we know what we know"], ["present-day party politics", "anniversary lists"],
        ["social history", "archaeology"],
        ["https://acoup.blog/feed/", "https://www.smithsonianmag.com/rss/history/", "https://www.medievalists.net/feed/", "https://publicdomainreview.org/rss.xml"],
    ),
    _starter(
        "business", "money", "Personal finance", "Clear, sober advice on saving, budgeting, debt and simple long-term investing for ordinary households",
        ["budgeting that lasts", "getting out of debt", "index funds and retirement savings", "how people think about money"], ["stock tips", "cryptocurrency", "get-rich-quick stories", "credit card promotions"],
        ["personal finance", "household budget"],
        ["https://awealthofcommonsense.com/feed/", "https://ofdollarsanddata.com/feed/", "https://www.mrmoneymustache.com/feed/"],
    ),
    _starter(
        "health", "health", "Healthy living", "What good evidence says about sleep, food, exercise and mood, in plain words",
        ["what new studies do and don’t show", "sleep", "exercise for ordinary people", "health myths checked"], ["supplement ads", "miracle cures", "weight-loss promotions"],
        ["sleep research", "exercise study"],
        ["https://theconversation.com/us/health/articles.atom", "https://sciencebasedmedicine.org/feed/", "https://www.strongerbyscience.com/feed/", "https://feeds.npr.org/1128/rss.xml"],
    ),
    _starter(
        "arts", "books", "Books", "Book reviews and essays that help find the next good read, fiction and nonfiction",
        ["thoughtful reviews", "overlooked and older books", "interviews with writers", "reading lists with reasons"], ["publishing business news", "giveaways and e-book deals", "celebrity memoir gossip"],
        ["book review", "currently reading"],
        ["https://lithub.com/feed/", "https://electricliterature.com/feed/", "https://bookriot.com/feed/", "https://feeds.npr.org/1032/rss.xml"],
    ),
    _starter(
        "arts", "music", "New music", "Reviews of new albums and interviews with musicians, in any genre",
        ["album reviews", "artists worth discovering", "how a record was made", "music from around the world"], ["celebrity gossip", "ticket sales", "chart news"],
        ["album review", "new album"],
        ["https://daily.bandcamp.com/feed", "https://thequietus.com/feed/", "https://feeds.npr.org/1039/rss.xml"],
    ),
    _starter(
        "play", "soccer", "Soccer", "Match analysis and stories from soccer leagues around the world, women’s and men’s",
        ["how a match was won", "tactics explained", "stories about players and clubs", "women’s leagues"], ["transfer rumors", "betting tips", "fantasy league advice"],
        ["football tactics", "match analysis"],
        ["https://feeds.bbci.co.uk/sport/football/rss.xml", "https://feeds.bbci.co.uk/sport/football/womens/rss.xml", "https://spielverlagerung.com/feed/", "https://www.allforxi.com/rss/index.xml"],
    ),
    _starter(
        "places", "travel", "Travel", "Stories and practical ideas for trips near and far, with more attention to places than to luxury",
        ["places off the usual routes", "trips by train, bike or on foot", "local food and customs", "practical advice from someone who went"], ["hotel and airline ads", "insurance and gear reviews", "credit card points", "influencer promotions"],
        ["train travel", "travel writing"],
        ["https://www.atlasobscura.com/feeds/places", "https://www.nomadicmatt.com/travel-blog/feed/", "https://www.wanderlustmagazine.com/feed/", "https://www.smithsonianmag.com/rss/travel/"],
    ),
]
