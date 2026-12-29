"""The two pages for people without a sign-in: what this is, and the privacy policy. Neither reads the database.

The policy says what the code does. If a change stores or sends something new about people, keeps it for longer or shorter,
or adds a service, change the text here and POLICY_DATE with it.
"""

from __future__ import annotations

from .page import HAS_LOGIN, HAS_PLAN, _e, _shell
from .plan_page import offer
from .web_app import APP_NAME, SOURCE_URL

POLICY_DATE = "December 29, 2026"

ABOUT = f"""
<h1>{APP_NAME}</h1>
<p>A calmer way to read the internet. You say what you’re interested in, and once a day you get a short edition of posts about it, with an end.</p>
<h2>How it works</h2>
<ul>
<li><b>You describe a topic</b> in your own words.</li>
<li><b>It looks through</b> blogs, newsletters, Bluesky and other public sources for new posts.</li>
<li><b>An AI model picks</b> the ones that fit, and says in a line why each one is there. The links go to the original posts.</li>
<li><b>You steer it</b> by liking posts or saying why one wasn’t for you, by saying what you’d change, or by telling it a bit about yourself.</li>
</ul>
<p>There are no ads and no endless scrolling.</p>
<h2>Your account</h2>
<p>You need an account, so that your topics, likes and saved posts are yours alone. You can make one with an email address, or with Google or GitHub. From those the app asks only for your basic profile and email address, and uses them to sign you in. The <a href="/privacy">privacy policy</a> says what is kept and who else gets to see it.</p>
"""

POLICY = """
<h1>Privacy policy</h1>
<p class="meta">{name} · Last changed {date}</p>
<p>In short: the app keeps what it needs to sign you in and to make your editions. It has no ads and no trackers, and your data isn’t sold. To pick posts, it sends what you wrote about your topics and yourself to an AI service, without your name or email address unless you wrote those there yourself.</p>

<h2>What is kept about you</h2>
<ul>
<li><b>Your login:</b> your email address, and your password in a scrambled form (a hash) that can’t be read back.</li>
<li><b>If you use Google or GitHub:</b> your name, your email address and whether it’s confirmed, the address of your profile picture, your account number there, and the sign-in tokens they issue.</li>
<li><b>Each sign-in:</b> when it was, your IP address, and which browser it came from. IP addresses are also counted for a short while, and wrong passwords for about an hour, to stop people from guessing passwords.</li>
<li><b>What you put in:</b> your topics and their sources, your profile, the posts you like or save, the ones you say aren’t for you and why, the feeds and people you add or dismiss, and your comments on what a topic should change.</li>
<li><b>What is made from that:</b> your editions, the AI model’s scores and notes on posts, suggested feeds and people, and how much of the daily limits you’ve used.</li>
<li><b>If you use the public board:</b> the name you picked there, which topics you posted and what the AI check said about them, which ones you subscribed to, and what you reported.</li>
<li><b>Agents you connect:</b> which ones, and what they changed.</li>
<li><b>If you’ve used a code for the paid plan:</b> which one, when, until when it lasts, and the note on whom it was for.</li>
<li><b>If you’ve gone to pay for the paid plan:</b> your customer number at Stripe, whether you pay by the month or the year, when that renews or ends, and whether a payment failed. Your card details go straight to Stripe and never come here.</li>
</ul>
<p>The app doesn’t record which pages or posts you open.</p>

<h2>What it’s used for</h2>
<p>To sign you in, to make and improve your own editions, to email you links for choosing a password, to sell you the paid plan if you want it, to run the public board and keep it clean, and to keep the site working and within its limits. Nothing else.</p>
<p><b>What Google and GitHub send</b> is used only to sign you in and show you your own account. It isn’t used for ads, isn’t sold, and never goes to the AI service or to any other company except Cloudflare, which stores it, and Stripe, which gets your email address if you go to pay for the paid plan.</p>

<h2>Who else gets some of it</h2>
<ul>
<li><b>Cloudflare</b> runs the site and its database, and sends its emails. Everything above is stored there, and every visit passes through it, with your IP address. On the forms to create an account or get a link for a new password, its Turnstile check may look at your browser and how you use the form, to tell people from bots.</li>
<li><b>OpenRouter, and the company running the AI model it picks,</b> get the text of your topics, your profile, your comments, some posts you liked or said weren’t for you and why, and the name you pick for the public board, along with the posts to choose from. The app asks OpenRouter to use only companies that don’t collect this for purposes of their own. They may still keep it for some time under their own terms, for example to prevent abuse.</li>
<li><b>Tavily,</b> a web search service, gets search words made from what you wrote when you have a new topic drafted.</li>
<li><b>Bluesky and the sites your topics read from</b> get the searches and requests needed to fetch posts. These come from the app, not from your browser, and don’t say who they’re for, unless the address of a private feed you added does.</li>
<li><b>Stripe,</b> a payment company, gets your email address and the number of your account here if you go to pay for the paid plan, and what you enter on its pages. It may also be the seller of the plan, under the name Link. It keeps what it has to under its own terms.</li>
<li><b>Google or GitHub</b> learn that you signed in here, if you use them for that.</li>
<li><b>Agents you connect</b> can read your topics, editions, saved posts and profile, and so can the company behind each one.</li>
<li><b>Everyone, if you post a topic to the public board,</b> can read the name you picked there, the topic with its description and sources, and its last few editions with the AI’s notes on why each post was picked. A note can give away something from your profile, or hint at what you liked or said wasn’t for you. Search engines may list these pages, and people can copy the topic. Nothing is posted unless you do it, and the number of subscribers is shown, but not who they are.</li>
<li><b>Anyone with the address of a topic’s RSS feed</b> can read that topic’s editions. A feed is off until you turn it on.</li>
</ul>
<p>Whoever runs this site can see what is in the database, though not your password. These companies may handle data in other countries than yours.</p>

<h2>Cookies</h2>
<p>One cookie keeps you signed in, for up to 30 days after your last visit. Signing in with Google or GitHub sets another for a few minutes, to finish that safely. A third remembers for up to a year that your browser has been in your account, so that other people’s wrong guesses don’t keep you out. Cloudflare may set its own to protect the site. None are for ads or for following you elsewhere.</p>

<h2>How long it’s kept</h2>
<ul>
<li><b>Your account and what’s in it</b> stay until they’re deleted. A topic you remove is switched off but kept for 30 days, with its editions, so that you can bring it back. If you take a topic off the public board, its subscribers can still copy it for 30 days, unless you switch that off when you take it down. Copies that others already made are theirs and stay. If you never choose a password after signing up, the account is deleted after a week.</li>
<li><b>You can clear</b> your profile, likes, “Not for me” answers and saved posts yourself at any time.</li>
<li><b>The record of a sign-in</b> goes when you sign out. If it runs out by itself, it is cleared within a day or so.</li>
<li><b>The list of what agents changed,</b> and how much of the daily limits you used, are cleared after 90 days.</li>
<li><b>Backups and records of daily runs</b> can hold deleted things for up to 30 more days.</li>
</ul>

<h2>Seeing or deleting your data</h2>
<p>You can delete your account yourself, under Settings &gt; Account. That deletes your login and everything listed above at once, except the counts of what was used that day and of who used a code for the paid plan, which are kept without your name, that someone reported a topic on the board, without who or what they wrote, copies of public posts, and backups. Write to {contact} from your account’s email address to ask what is kept about you, to have it corrected, or if you can’t sign in.</p>

<h2>If you wrote a post that shows up here</h2>
<p>The app keeps copies of public posts, with their authors’ names and links, to choose from and to show to readers. A topic on the public board shows the title and a link, and for a post on Bluesky only its author’s name and a link, each with the AI’s note on why it was picked. It may also suggest an author to readers, based on their public posts and profile. When a post is deleted on Bluesky, its text is cleared here too once a daily check notices. Most posts that no reader was shown, saved or liked are deleted 60 days after they were last found. To have something of yours taken out, write to {contact}.</p>

<h2>Changes and questions</h2>
<p>If this policy changes, the new text and its date will be on this page. For anything else, write to {contact}.</p>
<p><a href="/about">About {name}</a></p>
"""


YOUR_AI = """
<h2>Use your own AI</h2>
<p>If you already use an AI like Claude, you can connect it. Then you can ask it what’s in your editions, or have it make and change your topics. <a href="/your-ai">How to connect it</a></p>
"""

OPEN_CODE = f"""
<h2>The code is open</h2>
<p><a href="{SOURCE_URL}">Read it on GitHub</a>, or <a href="{SOURCE_URL}/tree/main/spike/worker#readme">run your own copy</a> on Cloudflare.</p>
"""


def render_about() -> str:
    more = '<p><a href="/sign-in">Sign in</a> or <a href="/sign-up">create an account</a></p>' if HAS_LOGIN.get() else "<p>It isn’t open to everyone yet.</p>"
    price = f"<h2>What it costs</h2><p>{offer()} Sales tax may be added where it applies.</p>" if HAS_PLAN.get() else ""
    return _shell("About", [], None, ABOUT + (YOUR_AI if HAS_LOGIN.get() else "") + price + OPEN_CODE + more, links={})


def render_privacy(contact: str) -> str:
    link = f'<a href="mailto:{_e(contact)}">{_e(contact)}</a>'
    return _shell("Privacy policy", [], None, POLICY.format(name=APP_NAME, date=POLICY_DATE, contact=link), links={})
