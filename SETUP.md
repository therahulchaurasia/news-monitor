# News Monitor: setup guide

Get new posts from AI, tech and SEO sites sent to your Telegram, with a short
summary under each link. It runs for free on GitHub, so it keeps working when
your computer is off. No AI is used, so it costs nothing to run.

- **Two Telegram chats:** an **AI** chat (AI and tech news) and an optional **SEO**
  chat (SEO and AI-search news). Each site is assigned to one of them.
- **Fast sites** (e.g. OpenAI, Anthropic, Google, Hacker News, Google's ranking-update
  dashboard) send each new post straight away.
- **Daily sites** (e.g. TechCrunch, Product Hunt, SEO blogs) don't send posts one by
  one. Their posts go into **one digest per chat** at 11:00 India time (05:30 UTC),
  with every new post included: keyword matches first, then the rest by site. The
  first 10 show a summary; the rest are listed under "Also new today". Digests are also saved as
  `digests/YYYY-MM-DD-ai.md` and `digests/YYYY-MM-DD-seo.md` in the repo.
- **Urgent SEO news** (titles with "core update", "spam update" or "ranking update")
  skips the digest and is sent at once.
- **Posting reminders:** "Pick today's post." at 12:00 and "Post ready? Queue it in
  Buffer." at 18:00 India time, to the AI chat. Change or remove them under
  `REMINDERS` near the top of `monitor.py`.
- Every site is checked every 15 minutes.
- The first check of a site only records what is already there, so you don't get flooded with old posts.

**Time needed:** about 30 minutes. **Cost:** free. No credit card needed.

---

## What you need

| Thing | Why | Cost |
|---|---|---|
| GitHub account | Runs the checks | Free |
| Telegram (phone and/or computer) | Where alerts arrive | Free |
| cron-job.org account | Starts a check every 15 minutes (GitHub's own timer is unreliable, often only ~2 runs a day) | Free |
| A computer with Git, Python 3.10+ and the GitHub CLI (`gh`) | For the one-time setup | Free |

> **If you're using Claude (Claude Code) to set this up:** give Claude this file
> and say "follow SETUP.md with me". Claude can run the terminal steps. **You**
> must do the steps marked 🔐 yourself: creating accounts, and copying or pasting
> secret tokens. Never paste a token into the chat. Claude reads it from a local
> file instead.

---

## Step 1: Copy the project into your own GitHub

1. Install the GitHub CLI from https://cli.github.com and log in:
   ```
   gh auth login
   gh auth refresh -h github.com -s workflow
   ```
   (The second command lets you upload the file that runs the checks.)

2. Copy the code and start a fresh history (this removes the original owner's
   "already seen" list):
   ```
   gh repo clone therahulchaurasia/news-monitor
   cd news-monitor
   rm -rf .git state.json digests
   git init -b main
   ```

3. Create **your own public repo** and upload:
   ```
   git add -A
   git commit -m "Initial news monitor"
   gh repo create news-monitor --public --source=. --push
   ```
   **Why public:** GitHub gives unlimited free run time to public repos. Private
   repos get 2,000 minutes a month, which is not enough for checks every 15
   minutes. Your secrets stay hidden either way (Step 3).

---

## Step 2: Create your Telegram bot 🔐

1. In Telegram, open **@BotFather** (it has a blue verified tick).
2. Send `/newbot`.
3. Choose a display name, e.g. `My News Alerts`.
4. Choose a username that ends in `bot`, e.g. `yourname_news_bot`.
5. BotFather replies with a **token** that looks like `123456789:AAH...`.
   **Keep it private.** Anyone with it can control your bot.
6. Open your new bot (tap the link BotFather gives), press **Start**, then send
   it a message like `hi`. This step is required: a bot can't message you
   until you message it first.

### Save the token locally

In the `news-monitor` folder, create a file named `.env` (it's already listed in
`.gitignore`, so it will never be uploaded) with this line:
```
TELEGRAM_BOT_TOKEN=paste-your-token-here
```
🔐 Do this yourself in a text editor. Don't paste the token into a chat.

### Find your chat ID

Run this in the `news-monitor` folder. It reads the token from `.env` and never
prints it:
```
python -c "import json,urllib.request;t=[l.split('=',1)[1].strip() for l in open('.env') if l.startswith('TELEGRAM_BOT_TOKEN=')][0];r=json.load(urllib.request.urlopen(f'https://api.telegram.org/bot{t}/getUpdates'));[print('chat id:',c['id'],c.get('type'),c.get('title','')) for u in r['result'] for k in ('message','channel_post','my_chat_member') if k in u for c in [u[k]['chat']]]"
```
- You should see `chat id: 123456789`. Add it to `.env` as a second line:
  ```
  TELEGRAM_CHAT_ID=123456789
  ```
- **Nothing printed?** Send the bot another message (make sure it actually
  sent, with ticks shown) and run it again.

---

## Step 3: Store the secrets in GitHub

This copies the two values from `.env` into GitHub's secret storage without
showing them on screen (run in Git Bash or another bash shell):
```
grep '^TELEGRAM_BOT_TOKEN=' .env | cut -d= -f2- | tr -d '\r\n' | gh secret set TELEGRAM_BOT_TOKEN
grep '^TELEGRAM_CHAT_ID='   .env | cut -d= -f2- | tr -d '\r\n' | gh secret set TELEGRAM_CHAT_ID
gh secret list
```
`gh secret list` should show both names.

### Optional: a separate SEO chat 🔐

Without this, SEO posts go to your main chat marked **[SEO]**.

1. In Telegram, create a **new channel** (☰ menu → **New Channel**). Name it e.g.
   `SEO News`, make it **Private**. (A group works too.)
2. Open the channel → its name at the top → **Administrators** → **Add Admin** →
   search your bot's username → add it. It only needs **Post Messages**.
3. Post any message in the channel, e.g. `hi`.
4. Run the chat-ID command from Step 2 again. Look for the line with your channel's
   name. Its id starts with `-100`.
5. Add it to `.env` as `TELEGRAM_CHAT_ID_SEO=-100...`, then store it in GitHub:
   ```
   grep '^TELEGRAM_CHAT_ID_SEO=' .env | cut -d= -f2- | tr -d '\r\n' | gh secret set TELEGRAM_CHAT_ID_SEO
   ```
   The next check sends SEO posts to the new channel.

---

## Step 4: First run

```
gh workflow run monitor.yml
```
Wait about a minute, then check:
```
gh run list --limit 1
```
It should say `completed success`. The log shows lines like
`[setup] OpenAI: recorded 20 existing posts, no alert`. That's expected:
the first run only records what already exists. Real alerts start with the next
new post.

---

## Step 5: Run every 15 minutes with cron-job.org

GitHub's built-in timer is "best effort" on free accounts and often runs only a
couple of times a day. cron-job.org pokes GitHub every 15 minutes instead.

### 5a. Create a limited GitHub token 🔐

1. Open https://github.com/settings/personal-access-tokens/new
2. Fill in:
   - **Token name:** `cron-job news-monitor`
   - **Expiration:** Custom, up to 1 year (set a calendar reminder to renew it)
   - **Repository access:** *Only select repositories* → your `news-monitor`
   - **Permissions → Repository permissions → Actions:** **Read and write**
     (Metadata: Read-only is added automatically). Nothing else.
3. Click **Generate token** and copy it (starts with `github_pat_`). GitHub shows it only once.

This token can only start checks on this one repo. If it leaked, the worst
anyone could do is trigger extra checks.

### 5b. Create the timer 🔐

1. Sign up at https://cron-job.org and click **Create cronjob**.
2. **Common** tab:
   - **Title:** `news-monitor`
   - **URL** (replace `YOUR-GITHUB-USERNAME`):
     ```
     https://api.github.com/repos/YOUR-GITHUB-USERNAME/news-monitor/actions/workflows/monitor.yml/dispatches
     ```
   - **Execution schedule:** Every **15 minutes**
3. **Advanced** tab:
   - **Headers:** add these:

     | Key | Value |
     |---|---|
     | `Accept` | `application/vnd.github+json` |
     | `Authorization` | `Bearer ` + your token (one space after "Bearer") |
     | `X-GitHub-Api-Version` | `2022-11-28` |
     | `Content-Type` | `application/json` (or click **Add Content-Type header now**) |

   - **Request method:** `POST`
   - **Request body:**
     ```
     {"ref":"main"}
     ```
4. Click **Test run**. You want **204 No Content**. Then click **Create**.

| Result | Meaning |
|---|---|
| 204 | Working |
| 401 | Token wrong, or "Bearer " missing |
| 403 | Token lacks *Actions: Read and write* |
| 404 | Wrong username/repo in the URL, or token not given access to this repo |
| 422 | Body isn't `{"ref":"main"}` or your branch isn't called `main` |

5. Confirm on GitHub that runs now appear every 15 minutes:
   ```
   gh run list --limit 5
   ```
   (They show as `workflow_dispatch`.)

---

## Step 6: Choose your sites

Edit `sources.yaml` (on GitHub: open the file → ✏️ pencil → edit → **Commit
changes**). Each site looks like:

```yaml
  - name: OpenAI                      # shown in the alert, must be unique
    url: https://openai.com/news/rss.xml
    type: feed                        # feed = RSS/Atom; page = normal web page
    speed: fast                       # fast = instant alert; daily = into the digest
    channel: ai                       # ai or seo; leave out for ai
```

For a site with no RSS feed, use `type: page` and `match:` with the start of its
article links, e.g.:
```yaml
  - name: Anthropic
    url: https://www.anthropic.com/news
    type: page
    match: /news/
    speed: fast
```
If a site's articles live under several paths, use `pattern:` (a regex on the
link's path) instead of `match:`, e.g. `pattern: ^/(news/|features/)?[a-z0-9-]+/?$`.
For `page` sites the alert uses the article's own headline.

**Digest keywords:** the `digest_keywords:` lists at the top of `sources.yaml`
(one under `ai:`, one under `seo:`) decide which daily posts make each digest
first. A post matches if its title or summary contains the word (not
case-sensitive; `agent` also matches "agents"). Keywords of 3 letters or fewer
(like `PR`, `GPT`, `GEO`) only match as whole words.
**Mostly off-topic sites:** add `only_if:` with a keyword list to a site, and only
its posts whose title or summary matches one are kept (see Ramp in `sources.yaml`).

**Changing the digest time:** edit `DIGEST_TIME_UTC` in `monitor.py` (UTC hours
and minutes) and the `"30 5 * * *"` line in `.github/workflows/monitor.yml`.

**Finding a site's feed:** try `/feed`, `/rss`, `/rss.xml` or `/feed.xml` on the
site, or ask Claude to find and test it.

**Sites that block scripts** (they return error 403, e.g. Search Engine Land): use
Google News instead. It runs a few hours behind, so use `daily`:
```
https://news.google.com/rss/search?q=site:example.com+when:7d&hl=en-US&gl=US&ceid=US:en
```

---

## Day-to-day

- **Run a check now:** repo → **Actions** → **news monitor** → **Run workflow**.
- **Send the digests now:** same button, tick **Send both daily digests (AI and
  SEO) now**. This sends whatever is queued, even if today's digests already went out.
- **Too many alerts:** move busy sites from `fast` to `daily`, remove them, or
  raise the Hacker News bar (e.g. `points=500` → `points=800` in its URL).
- **Digest too long:** move noisy sites out, or give them an `only_if:` list.
  `DIGEST_FULL` in `monitor.py` sets how many posts get a summary (default 10).
- **A site answers "too many requests" (HTTP 429):** it's skipped for an hour
  automatically (`[skip]` in the log). Nothing to do.
- **A site stopped working:** the run log shows `[error] SiteName: ...`. The other
  sites keep working.
- **Alerts suddenly come only ~twice a day:** your cron-job.org token probably
  expired. Make a new one (Step 5a) and update the `Authorization` header.

### Things to renew

| When | What |
|---|---|
| Before your token expires | New token (Step 5a), update the cron-job.org header |
| Before 10 March 2028 | GitHub retires API version `2022-11-28`; update the `X-GitHub-Api-Version` header to the current version listed at https://docs.github.com/rest/about-the-rest-api/api-versions |
| Every 60 days | Nothing. Each run saves `state.json`, which keeps GitHub from pausing the timer. |

---

## How it works (for the curious)

- `monitor.py`: fetches every site, compares against `state.json` (posts
  already seen), and sends new ones to Telegram. The summary under each link comes
  from the site's own description. No AI is used.
- `.github/workflows/monitor.yml`: the GitHub job that runs `monitor.py` and saves
  `state.json` back to the repo.
- `sources.yaml`: your site list and digest keywords.
- `digests/`: one markdown file per chat per day with that day's digest, handy for
  reading the news in other tools (or another Claude session).
- `.env`: your token and chat ID, **only on your computer**, never uploaded.

**Testing locally without sending anything:**
```
python -m venv .venv
.venv/Scripts/pip install -r requirements.txt      # Windows
# .venv/bin/pip install -r requirements.txt        # Mac/Linux
DRY_RUN=1 .venv/Scripts/python monitor.py
```
`DRY_RUN=1` prints the alerts instead of sending them. Note that it still marks
posts as seen in your local `state.json`, so don't commit that file afterwards.
