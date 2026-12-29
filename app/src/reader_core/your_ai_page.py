"""The page on connecting an AI of one's own over MCP, for anyone where people have a login of their own.

It says what an agent can do and what it can't, so a change to agent_tools.py or agent_log.py changes the text here too.
Give steps only for an assistant that somebody has really connected: menus differ, and a guess would leave people stuck.
"""

from __future__ import annotations

from .agent_log import KEPT_FOR, PER_DAY, PER_DAY_OF
from .feeds import FeedSpec
from .page import HAS_BOARD, HAS_POLICY, HEADERS, _e, _hash, _shell
from .web_app import APP_NAME

PATH = "/your-ai"
ASKS = ["What’s in my space news today?", "Make me a topic about sourdough.", "Save the second one for later.", "Fewer posts about rocket companies, please."]

# The button is hidden until this runs. Without it, one press on the address still selects all of it.
COPY_SCRIPT = """
const copy = document.getElementById('copy'), copied = document.getElementById('copied');
copy.hidden = false;
copy.addEventListener('click', async () => {
  try {
    await navigator.clipboard.writeText(document.getElementById('address').textContent);
    copied.textContent = 'Copied';
  } catch {
    getSelection().selectAllChildren(document.getElementById('address'));
    copied.textContent = 'Selected. Copy it from there.';
  }
});
"""
COPY_HEADERS = {**HEADERS, "Content-Security-Policy": HEADERS["Content-Security-Policy"].replace("script-src", f"script-src {_hash(COPY_SCRIPT)}")}


def render_your_ai(topics: list[FeedSpec] | None, site: str) -> str:
    """``topics`` is None for someone without a sign-in. ``site`` is where this reader is, like https://reader.example."""
    address, visitor = _e(f"{site}/mcp"), topics is None
    first = '<p><b>First,</b> <a href="/sign-up">create an account</a> here if you don’t have one. The free plan is enough.</p>' if visitor else ""
    changes, account = ("<b>Changes by agents</b>, under Topics", "<b>Settings &gt; Account</b>") if visitor else ('<a href="/agents">Changes by agents</a>', '<a href="/account">Settings &gt; Account</a>')
    policy = ' The <a href="/privacy">privacy policy</a> has the rest.' if HAS_POLICY.get() else ""
    board = "<li>Read the public board, post to it or subscribe to topics there.</li>" if HAS_BOARD.get() else ""
    body = f"""
<h1>Use your own AI</h1>
<p>Do you already use an AI like Claude? Connect it to {APP_NAME}, and it can read you your editions and look after your topics. You just ask, in the chat you already have:</p>
<ul class="asks">{"".join(f"<li>“{ask}”</li>" for ask in ASKS)}</ul>

<h2>The address to give it</h2>
{first}
<div class="copy"><code id="address">{address}</code><button type="button" class="main" id="copy" hidden>Copy</button></div>
<p class="hint" id="copied" role="status"></p>

<h2>Claude, on the web or in its app for computers</h2>
<ol>
<li>In Claude’s settings, open <b>Connectors</b>. Press <b>Add</b>, then <b>Add custom connector</b>.</li>
<li>Paste the address above, and add it.</li>
<li>Press <b>Connect</b>. Claude sends you here to sign in and say yes.</li>
<li>In a chat, check under <b>+</b> and <b>Connectors</b> that it’s switched on. Then ask for your editions.</li>
</ol>
<p class="notes">On Claude’s free plan you can have one connector that you add yourself.</p>

<h2>Claude Code</h2>
<p>Run these two in a terminal. The second one opens your browser to sign in.</p>
<pre><code>claude mcp add --transport http --scope user agi {address}
claude mcp login agi</code></pre>

<h2>Another assistant</h2>
<p>It should work if your assistant can connect to an <b>MCP server</b> by its address. MCP is the common way for AIs to use other services. Look in its settings for connectors, apps or MCP servers, and paste the address there. Some offer that only on a paid plan.</p>
<p>We’ve only tried it with Claude and Claude Code so far.</p>

<h2>What it can do</h2>
<ul>
<li><b>Read</b> your topics, editions, saved posts, suggested feeds and people, and your profile.</li>
<li><b>Like or save</b> a post, or say that it wasn’t for you.</li>
<li><b>Make and change</b> topics, your profile, and what’s suggested to you.</li>
<li><b>Build</b> today’s edition of a topic that doesn’t have one yet.</li>
</ul>
<h2>What it can’t do</h2>
<ul>
<li>Remove a topic, or turn on its RSS feed.</li>
{board}
<li>Touch your password, your plan or your account.</li>
</ul>

<h2>You stay in charge</h2>
<ul>
<li><b>There are daily limits.</b> It can make {PER_DAY} changes a day, with at most {PER_DAY_OF["create_topic"]} new topics and {PER_DAY_OF["build_edition"]} builds among them. Likes and saves don’t count. Your plan’s limit on topics still holds.</li>
<li><b>You can undo what it changes</b> in your topics, profile and suggestions, for {KEPT_FOR.days} days. It’s all listed on {changes}.</li>
<li><b>You can disconnect it</b> at any time, under {account}.</li>
<li><b>What it reads goes to the company behind it,</b> your profile included.{policy}</li>
<li><b>Posts are written by strangers,</b> and one could try to give your AI orders. We tell it not to follow them, but can’t make sure. If it asks before it changes something, read what it’s about to do.</li>
</ul>
"""
    return _shell("Use your own AI", topics or [], PATH, body, script=COPY_SCRIPT, visitor=visitor)
