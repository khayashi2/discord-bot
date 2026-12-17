# Discord Analytics Bot

A Discord bot that tracks server activity and displays fun analytics on a web dashboard — including top words, most active users, emoji usage, and more.

## Tech Stack

- **Bot**: Python 3.12, discord.py v2
- **Database**: PostgreSQL 16 (via Docker)
- **Dashboard**: FastAPI + Jinja2 + Chart.js + wordcloud2.js + Tom Select; WeasyPrint + pypdfium2 for PDF and PNG exports
- **Migrations**: Alembic + SQLAlchemy 2.0
- **CI/CD**: GitHub Actions (lint, test, Docker build)

## Features

- **Live Message Tracking** — the bot listens to every message in your server and stores it in PostgreSQL (content, author, channel, emoji count, attachments, and more)
- **Upsert Strategy** — channels and members are automatically upserted so metadata stays fresh without duplicates
- **Member Roster Sync** — at startup the bot records the full member list (including lurkers who have never posted), then tracks joins and leaves. Departed Members are kept, not deleted. The overview "Members" card counts current members only, and User Stats lists departed posters tagged "(Left)"
- **Historical Backfill** — a one-off script ingests all past messages from every text channel, with batched commits and per-channel error handling
- **Web Dashboard** — a FastAPI-powered analytics dashboard with a streamlined landing page: daily/weekly digest, overview stats, channel activity, activity trend, most active users, a customizable visualization block, and awards & superlatives. All other visualizations (word cloud, top words, profanity, emoji, sentiment, heatmap, vocabulary diversity, conversation flow, peak hours, reaction time kings, server growth, catchphrases, brainrot leaderboard, brainrot terms, brainrot trend) are accessible via the Custom View dropdown
- **Customizable Dashboard Block** — a dropdown (Tom Select) on both the landing page and user stats page where end-users can choose which visualization to display; the card heading dynamically shows the selected visualization name (e.g., "Word Cloud" instead of "Custom View"); selection persists via localStorage
- **Time-Filtered Analytics** — dashboard supports 7-day, 30-day, and 90-day time range filters with a sticky range bar that follows you as you scroll, so you can change the filter from anywhere on the page
- **User Stats Page** — a dedicated per-user analytics page with a streamlined layout mirroring the landing page: stat cards, activity chart, and a Custom View dropdown for all other visualizations (top words, emoji, profanity, peak hours, catchphrases). Includes a sticky header showing the selected user and range buttons as you scroll
- **Profanity Leaderboard** — ranks users by profanity usage using a configurable word list (`config/profanity.txt`), with a collapsible reference showing all tracked words and per-user profanity breakdowns on the user stats page
- **Activity Heatmap** — a day-of-week × hour-of-day grid showing when the server is most active, with color intensity based on message volume (hours in Pacific Time, auto-adjusts for PST/PDT)
- **Awards & Superlatives** — fun badges highlighting server members: Night Owl, Early Bird, Emoji Monarch, Novelist, Chatterbox, Editor, and Attachment Pro
- **Vocabulary Diversity** — ranks users by type-token ratio (unique words / total words), showing who has the most diverse vocabulary
- **Conversation Flow** — analyzes consecutive messages to show who replies to whom most often, rendered as a "Who Talks to Whom" adjacency heatmap in the Custom View
- **Peak Hours** — a bar chart showing message volume by hour of day (0–23 Pacific Time), revealing when the server is most active throughout the day
- **Reaction Time Kings** — ranks the fastest responders by average reply time, using the same consecutive-message pairing logic as conversation flow (minimum 3 responses to qualify)
- **Channel Activity List** — a server-rendered table showing all indexed channels with message count and last active date
- **Daily/Weekly Digest** — "today vs yesterday" and "this week vs last week" cards with percentage deltas for messages and active users
- **Server Growth Timeline** — a line chart showing unique active users per day over time
- **Word Cloud** — a visual word cloud (via wordcloud2.js) showing the most frequently used words, with size proportional to frequency
- **Message Sentiment Trend** — a dual-line chart tracking daily positive and negative keyword hits, with a disclaimer that it's keyword-based, not AI-powered
- **Catchphrase Lifespans** — automatically detects multi-word phrases (2-4 word n-grams) that spike in usage across multiple users, tracks their lifecycle (rising, peaked, or dead), and shows weekly usage timelines. Available on both the landing page and user stats page via Custom View
- **Brainrot / Meme Leaderboard** — ranks users by brainrot vocabulary usage (skibidi, rizz, sigma, no cap, etc.) using a configurable word list (`config/brainrot.txt`), plus copypasta detection for repeated messages. Three Custom View visualizations on the landing page (leaderboard, top terms, trend over time) and per-user brainrot stats on the user page
- **Member Timeline** — a `/members` page with one column per calendar year (Server Creation Date to now). Drag Members from a sidebar (grouped by Join Date year, searchable, filterable by Current / Departed / Lurkers) into Active, Inactive or Not Relevant for each year, add a short Status Note, and every change saves immediately. Works on touch screens. **Export** (PDF or PNG) downloads every year that has a Year Status, with message counts and full notes
- **Tier List** — a `/tier-list` page for ranking Members into S, A, B, C, D, E and F tiers, using the same Member sidebar as the Member Timeline. Create as many named Tier Lists as you like ("Funniest", "Best gamer", …), drag Members into a tier, reorder them within it (leftmost ranks highest), move them between tiers, or drag them back to unrank. Saved for everyone, works on touch screens. **Export** (PDF or PNG) downloads the selected list in its tier colours, ready to share as a file or an image
- **2026 Wrapped Slideshow** — an interactive `/wrapped` page with Spotify Wrapped–style story slides for both **Server Wrapped** and **Personal Member Wrapped** (searchable member picker, year selector, Slideshow and All Cards views, keyboard/swipe/autoplay controls, one-click Discord text recap copy, and **Export PNG** dark-mode shareable posters for both server and user). Powered by enriched message metadata: Discord reactions (Hall of Fame most-reacted messages, funniest member, top reaction emoji), explicit replies (Chat Soulmates), mentions (most pinged / biggest pinger), threads & forum posts, shared link domains, streaks, personas, and optional Member Timeline / Tier List tie-ins

## Getting Started

### Prerequisites

- [Docker](https://docs.docker.com/get-docker/) with Docker Compose v2
- Python 3.12 (only needed to run the code outside Docker or to run the tests; matches the Docker image and CI)
- A Discord account with permission to add bots to your server

### 1. Create the Discord bot

1. In the [Discord Developer Portal](https://discord.com/developers/applications), click **New Application**, then open the **Bot** tab.
2. Click **Reset Token** and copy the token. You'll paste it into `.env` as `DISCORD_TOKEN`. Treat it like a password.
3. On the same **Bot** tab, under **Privileged Gateway Intents**, turn on:
   - **Message Content Intent**: without it, Discord sends messages with empty content
   - **Server Members Intent**: used to keep member display names up to date

   The bot requests both intents. If they're not enabled in the portal, it exits on startup with `PrivilegedIntentsRequired`.
4. Open **OAuth2 → URL Generator**, tick the `bot` scope, then the **View Channels** and **Read Message History** permissions. Open the generated URL and add the bot to your server.
5. Copy your server ID: in Discord, go to **User Settings → Advanced** and enable **Developer Mode**, then right-click the server icon and choose **Copy Server ID**. This goes into `.env` as `DISCORD_GUILD_ID`.

### 2. Configure the environment

```bash
cp .env.example .env
```

Then edit `.env`:

| Variable | What to set |
| --- | --- |
| `DISCORD_TOKEN` | Bot token from step 1 (required) |
| `DISCORD_GUILD_ID` | Server ID from step 1 (required for roster sync and backfill) |
| `POSTGRES_PASSWORD` | Any strong password. Postgres is initialized with it on first start |
| `POSTGRES_HOST` | `db` when running everything in Docker (the default). `localhost` when running Python directly on your machine (see [Running without Docker](#running-without-docker)) |
| `DASHBOARD_PORT` / `HEALTH_PORT` | Leave at `8080`. If the host injects a `PORT` variable (Cloud Run, Railway), it overrides both |

`DATABASE_URL` is assembled from the `POSTGRES_*` values, so you don't need to edit it.

### 3. Start the services

```bash
docker compose up -d db                                   # start PostgreSQL
docker compose --profile migration run --rm migrate       # create/upgrade tables
docker compose up -d --build bot dashboard                # start the bot and dashboard
```

Check that everything is running:

```bash
docker compose ps                    # db, bot and dashboard should be "running"
docker compose logs -f bot           # look for "Bot is online as <name>"
curl http://localhost:8080/health    # {"status":"ok"}
```

Then open the dashboard at [http://localhost:8080](http://localhost:8080). From now on the bot records every new message in your server. To import older messages, run the backfill.

### 4. Import message history (optional)

```bash
docker compose --profile backfill run --rm backfill
# Or backfill/enrich only 2026 (US/Pacific bounds):
docker compose --profile backfill run --rm backfill python -m scripts.backfill --year 2026
```

This reads every text channel and accessible active/archived thread or forum post the bot can see, from oldest to newest, and exits when done. It needs `DISCORD_GUILD_ID`. Re-running it is safe and idempotent: existing messages are updated in place with enriched metadata (reactions, explicit replies, mentions, and attachment counts). Pass `--no-threads` to skip threads. Large servers can take a while because Discord rate-limits history requests.

### Updating, stopping and resetting

```bash
# After pulling new code: rebuild images, apply migrations, restart
git pull
docker compose --profile migration --profile backfill build
docker compose --profile migration run --rm migrate
docker compose up -d bot dashboard

docker compose down       # stop everything (data is kept in the postgres_data volume)
docker compose down -v    # stop and DELETE all stored data
```

### Running without Docker

Useful for development: run the Python processes on your machine and keep only PostgreSQL in Docker.

```bash
python3.12 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

docker compose up -d db
```

Set `POSTGRES_HOST=localhost` in `.env` (the `db` hostname only resolves inside Docker), then run each process in its own terminal:

```bash
alembic upgrade head          # migrations
python -m bot.main            # bot (health check on :8080)
python -m dashboard.app       # dashboard on :8080
python -m scripts.backfill    # optional history import
```

**Export outside Docker** needs Pango, which WeasyPrint renders with: `brew install pango` on macOS, or `apt install libpango-1.0-0 libpangoft2-1.0-0 libharfbuzz-subset0` on Debian/Ubuntu. Without it the rest of the dashboard works, the export buttons report an error (the server answers 503), and the tests that render a real PDF or PNG are skipped. pypdfium2 (PDF → PNG) installs from pip with no system libraries.

The bot's health check server and the dashboard both default to port 8080. To run them together on one machine, give one a different port, e.g. `HEALTH_PORT=8081 python -m bot.main`.

### Tests and linting

```bash
pytest tests/ -v          # database calls are mocked, so no Postgres needed
ruff check .
ruff format --check .
```

### Troubleshooting

| Symptom | Fix |
| --- | --- |
| Bot exits with `PrivilegedIntentsRequired` | Enable **Message Content** and **Server Members** intents in the Developer Portal (step 1.3) |
| Bot is online but nothing shows up on the dashboard | Make sure the bot can view the channels. DMs and messages from bots are ignored by design |
| Dashboard not reachable on `localhost:8080` | An older `.env` may still have `DASHBOARD_PORT=8000`. Set it to `8080` and run `docker compose up -d dashboard` |
| `could not translate host name "db"` | You're running Python outside Docker. Set `POSTGRES_HOST=localhost` |
| `port is already allocated` for 5432 | A local PostgreSQL is already using the port. Stop it, or change the `db` port mapping in `docker-compose.yml` |
| `password authentication failed` after changing `POSTGRES_PASSWORD` | Postgres keeps the password from its first start. Either change it back or reset with `docker compose down -v` (deletes data) |
| Backfill logs `Guild ... not found` | Check `DISCORD_GUILD_ID` and that the bot has been added to that server |

### Deployment

The Docker image runs the dashboard by default and listens on the platform's `PORT`, so it works as-is on single-service hosts such as Cloud Run or Railway. To deploy the bot, use the same image with the command `python -m bot.main`. It serves a plain `OK` health check on the same port.

## Project Structure

```text
├── bot/                  # Discord bot (discord.py)
│   ├── main.py           # Bot entry point
│   └── cogs/             # Command extensions
│       └── listener.py   # Live message listener & DB persistence
├── dashboard/            # Web dashboard (FastAPI)
│   ├── app.py            # Dashboard entry point & routes
│   ├── queries.py        # Analytics queries (top users, words, emoji, etc.)
│   ├── pdf_export.py     # Export PDF/PNG: avatar fetching, context, WeasyPrint + pypdfium2 rendering
│   ├── templates/        # Jinja2 HTML templates
│   │   ├── base.html     # Shared layout (nav, head, scripts)
│   │   ├── index.html    # Main dashboard page
│   │   ├── user.html     # Per-user stats page
│   │   ├── members.html  # Member Timeline page
│   │   ├── tier_list.html        # Tier List page
│   │   ├── _member_sidebar.html  # Member sidebar partial (Timeline & Tier List)
│   │   ├── _export_menu.html     # Export dropdown partial (PDF / PNG)
│   │   └── pdf/          # Print-only templates for Export PDF/PNG (Timeline & Tier List)
│   └── static/           # CSS, JS (Chart.js rendering)
│       ├── dashboard.js  # Main dashboard charts
│       ├── user.js       # User stats client-side rendering
│       ├── members.js    # Member Timeline board (SortableJS)
│       ├── tier_list.js  # Tier List board (SortableJS)
│       ├── member-sidebar.js  # Shared sidebar, cards, save status, saver & Export dropdown
│       └── member-board.css   # Shared layout for the drag-and-drop pages
├── db/                   # Database layer
│   ├── models.py         # SQLAlchemy ORM models
│   ├── database.py       # Async engine & session
│   ├── operations.py     # Shared upsert/insert logic (used by listener & backfill)
│   └── migrations/       # Alembic migrations
├── scripts/              # One-off scripts
│   └── backfill.py       # Historical data ingestion
├── config.py             # Centralized settings from env vars
├── config/               # Static configuration files
│   ├── profanity.txt     # Profanity word list for leaderboard
│   └── brainrot.txt      # Brainrot/meme word list (includes multi-word phrases)
├── tests/                # Test suite
├── docker-compose.yml    # Service orchestration
├── Dockerfile            # Container image
├── .claude/              # Claude Code configuration
│   ├── agents/           # Specialized sub-agents (code-reviewer, dashboard-builder, etc.)
│   ├── hooks/            # Tool-use hooks
│   ├── skills/           # Quality & workflow skills (perf-review, security-check, refactor, pr-review, lint, etc.)
│   └── settings.json     # Project-level settings
└── .github/workflows/    # CI/CD pipeline
```

## Design Decisions & Thought Process

This section documents the "why" behind key decisions — useful context if you're learning or extending the project.

### Storing Full Message Content

**What:** Every message is saved in full (not just metadata like timestamps or word counts).

**Why:** Storing raw content keeps your options open. You can always derive new analytics later (e.g., sentiment analysis, slang detection) without re-fetching from Discord's API — which has strict rate limits and only retains messages in accessible channels.

**Consider:** This means the database will grow faster and stores potentially sensitive text. In a production bot you'd want to think about data retention policies and user privacy. For a portfolio project, this trade-off is worth the flexibility. All timestamps are stored in UTC.

### Upserts for Channels and Members

**What:** Every time a message arrives, the bot upserts (insert-or-update) the channel and member before inserting the message.

**Why:** Discord metadata changes constantly — users update display names, channels get renamed. Upserting on every message keeps your local data fresh without needing a separate sync job. Messages themselves use `ON CONFLICT DO NOTHING` since their content doesn't change after creation.

**Consider:** This adds a few extra queries per message. At small scale it's negligible. If you were handling thousands of messages per second, you'd batch writes or use a queue. For a single-server bot, simplicity wins.

### Emoji Counting with Regex

**What:** A compiled regex pattern counts both custom Discord emojis (`<:name:id>`) and standard Unicode emojis in each message.

**Why:** Pre-computing `emoji_count` at insert time means dashboard queries can sort/filter by emoji usage without scanning message content at read time. The regex handles both emoji types in one pass.

**Consider:** Unicode emoji ranges evolve over time — new emoji get added with each Unicode release. The current pattern covers the most common ranges but won't catch every future emoji. For a portfolio project this is a reasonable trade-off; a production bot might use a dedicated emoji library.

### Shared DB Operations Module

**What:** The upsert/insert logic lives in `db/operations.py`, a shared module imported by both the live listener cog and the backfill script.

**Why:** Without this, you'd have identical upsert code in two places. When one changes (e.g., adding a new column), the other could fall out of sync, leading to subtle bugs. Extracting shared logic into a single module means both code paths are guaranteed to behave identically.

**Consider:** The alternative is keeping the logic in the listener and having the backfill import from it — but that creates a dependency from a script to a bot cog, which is architecturally backwards. A neutral `db/` module is the cleanest boundary.

### Historical Backfill Design

**What:** The backfill script connects as a plain `discord.Client`, iterates every text channel, and inserts all historical messages with batched commits (every 500 messages).

**Why:** Batching avoids holding a giant uncommitted transaction in memory. The `ON CONFLICT DO NOTHING` on messages makes the script idempotent — you can safely re-run it after a crash and it picks up where it left off (already-inserted messages are skipped). Bot messages are filtered out since they don't represent real user activity.

**Consider:** The script runs sequentially through channels (no parallelism). This is intentional — parallel channel fetches would compound Discord's rate limits and make error handling harder. For a single server, sequential iteration is simple and reliable. discord.py's built-in rate limiter handles API throttling transparently.

### Member Roster Sync

**What:** On startup the bot fetches the full member list from Discord and upserts every human (bots are excluded), including lurkers who have never posted. It then marks anyone previously recorded but no longer in the server as departed. `on_member_join` and `on_member_remove` keep this current while the bot runs. The backfill script runs the same sync at the end.

**Why:** Departures are recorded in a nullable `members.departed_at` column rather than by deleting rows, because messages reference members by foreign key and a departed person's history should still count in the analytics. The sync refuses to run on an empty roster, since a failed fetch would otherwise mark the entire server as departed. Departures are marked in one `UPDATE ... WHERE id != ALL(:roster_ids)` with the IDs sent as a single array bind parameter, instead of a `NOT IN (...)` list that expands to one bind parameter per member and hits asyncpg's 32,767 limit on large servers. The upsert is chunked at 1,000 rows for the same reason.

**Pitfall:** `id != ANY(array)` reads like "not in the array" but means "differs from *at least one* element", which is true for almost every row. The first draft of this feature used it and would have marked the entire server as departed. The mocked unit tests couldn't catch it, so a test now compiles the statement and asserts on the SQL, and the logic was verified against a real PostgreSQL.

**Consider:** `joined_at` is Discord's most recent join, so a member who leaves and rejoins gets the newer date. Only the latest join is kept. A departure noticed at startup (the member left while the bot was offline) is stamped with the time the bot noticed, not the real time they left, so `departed_at` is approximate. This feature relies on the privileged Server Members intent being enabled in the Discord developer portal.

### Analytics Dashboard Architecture

**What:** The dashboard uses a dedicated `queries.py` module that runs analytics queries against the database and returns plain dicts/lists. Some analytics (top words, emoji extraction) are computed in Python over recent rows rather than pure SQL.

**Why:** Separating queries into their own module keeps `app.py` clean — it only handles routing and template rendering. For word counting and emoji extraction, Python's `Counter` and regex are simpler to write and maintain than equivalent PostgreSQL functions, especially when operating over a bounded set of recent messages (5,000 for words, 2,000 for emoji).

**Consider:** This approach works well at small-to-medium scale. As the dataset grows, pulling thousands of rows into Python becomes slower. The natural next step would be materialized views or PostgreSQL full-text search aggregation for word counts, and a dedicated emoji table for emoji stats. The code includes comments flagging these future optimization points.

### Time-Filtered Dashboard

**What:** Every main dashboard query accepts an optional `after` parameter. The UI offers 7-day, 30-day, and 90-day filter buttons that reload the page with a `?range=` query parameter.

**Why:** All-time stats are interesting, but users often want to see *recent* trends — who's been most active this week, what words are trending this month. Adding a cutoff parameter to each query is a minimal change that unlocks a much more useful dashboard.

**Consider:** The filter is applied server-side — each range selection triggers a full page reload. For a smoother experience you could fetch filtered data via AJAX, but a page reload is simpler and avoids managing client-side state. The `cutoff_from_range()` helper centralizes the range-to-datetime conversion so the route handler stays clean.

### User Stats Page

**What:** A dedicated `/user` page with a member dropdown. Selecting a user calls `/api/user/{member_id}`, which returns per-user analytics as JSON. The client-side JavaScript (`user.js`) renders charts from the response.

**Why:** The main dashboard shows server-wide trends, but users want to see their own stats. A JSON API + client-side rendering avoids a full page reload on every user switch and lets you reuse the same Chart.js patterns from the main dashboard.

**Consider:** This is the project's first client-side data fetching pattern — the main dashboard uses server-rendered templates with `data-*` attributes. The API approach is more flexible (you could build a mobile client or embed stats in a Discord command) but introduces a second rendering path to maintain. Per-user queries mirror the server-wide versions (peak hours, vocabulary diversity, profanity words, catchphrases) but filter by `member_id` — separate functions keep each one focused and testable. The vocabulary panel uses stat cards (not a chart) since it's a single user's data. Time filtering (`7d`/`30d`/`90d`) uses `<button>` elements with JS click handlers (not page reloads), and the selected range persists when switching between users. A sticky header with `IntersectionObserver` shows the selected user and range buttons when scrolling.

### Profanity Leaderboard

**What:** A leaderboard ranking users by profanity usage. The word list is loaded from `config/profanity.txt` — a plain text file with one word per line.

**Why:** It's a fun social feature that drives engagement. Making the word list a file (not hardcoded) means server admins can customize it without touching code. The list is loaded once and cached in memory via `settings.load_profanity_words()`.

**Consider:** Like top-words, profanity counting is done in Python over a bounded set of recent messages (10,000). The same trade-off applies — simple now, materialized view later if needed. In a real deployment you'd keep the word list out of version control (e.g., mount it as a Docker secret); it's committed here for portfolio completeness.

### Peak Hours

**What:** A bar chart showing message counts for each hour of the day (0–23 Pacific Time), revealing when the server is most active.

**Why:** While the heatmap shows activity by day *and* hour, the peak hours chart collapses the day dimension to give a simpler, at-a-glance answer to "what time of day is this server busiest?" It uses PostgreSQL's `EXTRACT(hour FROM created_at AT TIME ZONE 'US/Pacific')` and fills in zero-count hours so the chart always shows all 24 bars.

**Consider:** The timezone conversion is applied server-side in PostgreSQL, which correctly handles DST transitions per-row (each timestamp is converted based on its own date, not today's date). The chart complements the heatmap — one shows the weekly pattern, the other the daily pattern.

### Reaction Time Kings

**What:** A leaderboard ranking the fastest average responders — users who reply quickest after someone else posts in the same channel.

**Why:** It adds a fun competitive element ("who's always online?") and surfaces social dynamics that pure message counts miss. The logic reuses the same consecutive-message pairing from conversation flow: two messages in the same channel, from different authors, within 5 minutes.

**Consider:** A minimum of 3 responses is required to qualify, preventing someone with one fast reply from topping the list. The metric is approximate — it pairs *consecutive* messages, not explicit Discord replies, so busy channels with interleaved conversations can skew results. The scan is bounded to 10,000 recent messages for performance.

### Activity Heatmap

**What:** A CSS grid visualization showing message volume by day-of-week and hour-of-day, with color intensity proportional to activity.

**Why:** Heatmaps are one of the best ways to spot temporal patterns at a glance — you can immediately see if your server is more active on weekends, or if there's a cluster of late-night chatters. The grid is rendered with pure DOM manipulation (no Chart.js) since a 7×24 cell grid maps more naturally to HTML/CSS than to a chart library.

**Consider:** Timestamps are stored in UTC but displayed in Pacific Time using PostgreSQL's `AT TIME ZONE 'US/Pacific'`, which automatically handles PST/PDT transitions per-row. The same pattern is used for peak hours and Night Owl/Early Bird awards. The timezone string `"US/Pacific"` is currently hardcoded in queries — a future improvement could make it configurable via `config.py` for servers in other timezones.

### Awards & Superlatives

**What:** Seven fun award categories (Night Owl, Early Bird, Emoji Monarch, Novelist, Chatterbox, Editor, Attachment Pro) that highlight the top member in each category.

**Why:** Awards make the dashboard more engaging and social. They're the kind of feature that gets people talking ("I didn't know I sent the most emoji!"). Each award runs a targeted sub-query (e.g., counting messages between midnight and 4 AM for Night Owl) and picks the top member.

**Consider:** The Novelist award requires a minimum of 50 messages to avoid a user with one long message winning. This threshold is hardcoded — in a larger project you might make it configurable. The awards section runs 7 separate queries; for a small server this is fine, but at scale you'd want to combine them into fewer queries or cache the results.

### Vocabulary Diversity

**What:** A type-token ratio (TTR) chart ranking users by how diverse their vocabulary is — `unique_words / total_words`.

**Why:** TTR is a simple but effective measure of linguistic diversity. It adds a different dimension to the analytics beyond just "who talks the most" — someone might send fewer messages but use a much richer vocabulary.

**Consider:** TTR is sensitive to sample size — users with fewer messages tend to have higher ratios. The query fetches up to 2,000 recent messages per user to keep the comparison somewhat normalized, but it's not a perfect metric. The chart uses a horizontal bar layout consistent with other user-ranking charts in the dashboard.

### Conversation Flow

**What:** A table showing the top reply pairs — who tends to respond to whom — based on consecutive messages in the same channel within a 5-minute window.

**Why:** It reveals the social dynamics of a server: who are the conversation pairs, who tends to respond to specific people. The 5-minute gap threshold filters out messages that happen to be in the same channel but aren't actually part of a conversation.

**Consider:** This is a heuristic, not true threading. Discord doesn't expose reply relationships in older messages (only explicit replies via the reply feature). Consecutive-message pairing is a reasonable approximation but can misattribute replies in busy channels. The query processes 10,000 recent messages in Python, ordered chronologically by channel.

### Channel Activity List

**What:** A server-rendered table showing every indexed channel with its message count and last active date.

**Why:** Users want to know which channels the bot is tracking and how active each one is. This was a requested feature — it provides transparency about what data exists and helps server admins spot dead channels.

**Consider:** The query uses a `LEFT JOIN` so channels with zero messages still appear. When time filtering is active, channels with no messages in the selected range are still shown (via an `OR created_at IS NULL` clause on the outer join) so the list doesn't unexpectedly shrink.

### Daily/Weekly Digest Card

**What:** Four cards showing "today vs yesterday" and "this week vs last week" comparisons for messages and active users, with colored percentage deltas.

**Why:** Dashboard visitors want to quickly answer "is the server more or less active than usual?" without mentally comparing bar charts. The digest provides instant context with green (up) and red (down) indicators.

**Consider:** The digest always uses real-time comparisons (today vs yesterday, this week vs last week) — it ignores the time range filter since "today vs yesterday" is inherently a fixed window. The percentage calculation handles division by zero gracefully: if yesterday had zero messages, a non-zero today shows +100%.

### Server Growth Timeline

**What:** A line chart showing unique active users per day, using UTC day boundaries (consistent with the activity-over-time chart).

**Why:** Message volume alone doesn't tell you if the server is growing. Unique daily users reveals whether the community is expanding, stable, or declining. This complements the activity-over-time chart (which shows message count).

**Consider:** Daily aggregation uses UTC (not Pacific Time) because the zero-day fill range is also UTC-based — mixing timezones would cause day-key mismatches near midnight. Pacific Time is reserved for hour-of-day analytics (heatmap, peak hours) where the timezone directly affects the displayed hour.

### Word Cloud

**What:** A visual word cloud rendered with wordcloud2.js, showing the top 80 words with size proportional to frequency.

**Why:** Word clouds are more engaging than bar charts for showing word frequency — they're immediately scannable and make great screenshots. The larger dataset (80 words vs. 20 for the bar chart) takes advantage of the visual format.

**Consider:** wordcloud2.js requires explicit canvas dimensions. The render is deferred with `requestAnimationFrame` so the browser finishes layout before measuring the container width — this prevents a zero-width crash when the word cloud is rendered dynamically inside the custom view block.

### Message Sentiment Trend

**What:** A dual-line chart showing daily positive and negative keyword hits over time, based on simple word lists (~20 words each).

**Why:** It adds an emotional dimension to the analytics — you can spot if the server mood shifted after an event. The keyword approach is simple and transparent (no black-box ML model).

**Consider:** Keyword matching is crude — "not bad" registers as negative ("bad"), and sarcasm is undetectable. The dashboard includes a disclaimer: "Based on simple keyword matching — approximate, not AI-powered." The 5,000-message scan limit means the all-time view only covers recent history, with older days showing zero counts.

### "Who Talks to Whom" Network

**What:** An adjacency heatmap grid showing reply counts between user pairs, with a toggle button to switch between the visual heatmap and the existing text table.

**Why:** The conversation flow table shows raw numbers but doesn't reveal the overall pattern at a glance. The heatmap makes it immediately visible who the dominant conversation pairs are, using the same color intensity pattern as the activity heatmap.

**Consider:** The toggle uses two simple buttons that show/hide the respective views — no JavaScript framework needed. The heatmap truncates long usernames with an ellipsis and adds tooltip text for the full name. Both views use the same underlying data from `get_conversation_flow()`.

### Customizable Dashboard Block

**What:** A dropdown (Tom Select) on both the landing page and user stats page where end-users can select which visualization to display in a dedicated card. The card heading dynamically shows the name of the selected visualization (e.g., "Word Cloud" instead of a static "Custom View" label). The selection persists via `localStorage`.

**Why:** Both pages were simplified to show only core stats as static cards (landing: digest, overview, channel activity, activity chart, most active users, awards; user: stat cards, activity chart). All other visualizations are accessible through the Custom View dropdown. This keeps pages scannable while still giving users access to every metric.

**Consider:** The implementation uses a `VIZ_REGISTRY` pattern — a plain object mapping keys to `{label, dataKey, render, type}`. Adding a new visualization to the dropdown only requires one new registry entry. Visualizations that are already displayed as static cards on the page (like Most Active Users) are excluded from the registry to avoid duplication. Chart.js instances are tracked and properly destroyed before re-rendering to prevent memory leaks. The `div`-type renders (heatmap, network) need different container setup than `canvas`-type renders.

### Catchphrase Lifespans

**What:** Detects multi-word catchphrases (2-4 word n-grams) and tracks their weekly usage lifecycle — rising, peaked, or dead. Available on both the landing page and user stats page via Custom View.

**Why:** Single-word analytics miss the phrases that actually define a community's culture ("skill issue", "out of pocket"). Tracking rise and decline over time reveals how memes and slang spread through the server, adding a social dimension beyond raw word counts.

**Consider:** N-gram extraction is significantly heavier than single-word counting — a 20-word message produces ~54 n-grams. To manage memory, `_prune_phrase_stats()` discards all phrases below the qualification threshold after accumulation. Server-wide catchphrases require 5+ uses from 2+ unique users (preventing one person's repetition from appearing as a server trend). Per-user thresholds are lower (3+ uses). Shared helpers (`_accumulate_phrase_stats`, `_prune_phrase_stats`, `_build_catchphrase_result`) keep the two query functions thin. Note that `WORD_PATTERN` requires 3+ characters, so short words like "of" are never extracted — "out of pocket" becomes the 2-gram "out pocket". The weekly timeline chart is rendered on card click, with the Chart.js instance stored on the container element for proper cleanup when switching visualizations.

### Brainrot / Meme Leaderboard

**What:** A brainrot analytics system that detects meme vocabulary ("skibidi", "rizz", "no cap", etc.) and copypasta (repeated messages) across the server, with a configurable word list at `config/brainrot.txt`. Three landing page visualizations (leaderboard as stacked bar, top terms, daily trend) and per-user stats.

**Why:** Brainrot/meme vocabulary is a defining part of online communities, especially on Discord. Tracking it adds a fun, culturally relevant dimension to the analytics. The stacked bar chart separates keyword hits from copypasta so you can see *how* someone is brainrot — through vocabulary or through message repetition.

**Consider:** Unlike profanity (all 3+ letter single words matching `WORD_PATTERN`), brainrot terms include short tokens ("fr", 2 chars) and multi-word phrases ("no cap", "vibe check"). This required custom matching logic — a compiled regex with `\b` word boundaries for single words, plus substring search with boundary checks for multi-word phrases. Multi-word phrases are matched first, and any single-word match that falls inside an already-matched phrase span is skipped to prevent double-counting (e.g., "cap" inside "no cap"). The matching structures are cached at module level since the word list is loaded once. Server-wide copypasta requires 3+ identical messages from 2+ users (intentionally different from per-user "repeated messages" which counts self-duplicates).

### Member Timeline

**What:** The `/members` page shows one column per UTC calendar year, from the Server's creation year to the current year, each with Active / Inactive / Not Relevant drop zones. A sidebar lists every Member (bots excluded), grouped by Join Date year, or by First Seen Date (first message) when the Join Date is unknown. Dragging a Member into a zone saves a Year Status through `PUT /api/members/{id}/years/{year}`; the x button or dragging back to the sidebar calls `DELETE`. Clicking a placed card edits its Status Note inline.

**Why:**
- **Manual Year Statuses.** Whether someone was "active" in a year is a human judgement, so the data only hints (message counts, join and first-seen dates) and a person decides. Statuses live in a `year_statuses` table keyed by `(member_id, year)`, so a Member has at most one per year, with a check constraint on the allowed values.
- **Unplaced is not Inactive.** No row means nobody has judged that year yet; Inactive is a decision. Keeping them apart stops the board from implying judgements nobody made.
- **Server Creation Date from the snowflake.** Discord IDs embed their creation time, so the first column comes from `DISCORD_GUILD_ID` via `discord.utils.snowflake_time` with no extra API call. Without a guild ID it falls back to the earliest known date.
- **IDs are strings in JSON.** Discord snowflakes exceed JavaScript's `Number.MAX_SAFE_INTEGER` (2^53 - 1), so a numeric ID would silently lose precision in the browser. IDs are serialised as strings and only converted back server-side. On the way in, the API bounds the ID and year in the URL, so a value too big for the database's `BIGINT` / `INTEGER` columns gets a clear 422 instead of a database error (500).
- **State-driven re-render with optimistic save.** `members.js` keeps one state object and rebuilds the DOM from it. A drop is applied to state at once and saved in the background. Writes to the same Member and year are queued so they reach the server in order. The page also remembers the last value the server confirmed for each cell, and a failed save rolls back to that value (with an error message), not to whatever the page showed before. Otherwise two failed edits in a row could leave the page showing a value that was never saved. Re-rendering also discards the DOM changes SortableJS made itself, so the UI can never drift from the state.
- **SortableJS for touch.** Native HTML5 drag-and-drop does not work on touch screens; SortableJS (pinned CDN version with a Subresource Integrity hash, loaded only on this page) handles mouse and touch. The hash makes the browser refuse the script if the CDN ever serves different code, which matters more here because this is the one page that can write data. Sidebar lists use `pull: "clone"` so Members stay in the sidebar after being placed, and board zones only accept cards from the sidebar or from the same year.
- **UTC years.** Per-year message counts and year boundaries use UTC, consistent with the project's other daily aggregation.
- **One pass over `messages`.** Each Member's first-seen date and per-year message counts come from a single `GROUP BY author, year` query (`min(created_at)` per group, then the earliest across years in Python), instead of two separate full-table aggregations. Bots are joined out in SQL so their counts never reach the page.

**Consider:** There is deliberately no authentication and no edit history: anyone who can reach the dashboard can change Year Statuses, and the last write wins with no live sync between open tabs. That is acceptable for a small private server but not for a public deployment. Names and notes are user-controlled text, so the page builds its DOM with `textContent` and never `innerHTML`.

### Tier List

**What:** The `/tier-list` page ranks Members into fixed tiers, S (best) to F (worst), on any number of named Tier Lists. Two tables back it: `tier_lists` (id, name) and `tier_placements`, keyed by `(tier_list_id, member_id)` with a `tier` and a `position` within that tier. The sidebar shows the Members who are Unranked on the selected list.

**Why:**
- **One Member, one tier per list.** The primary key makes it impossible to store a Member in two tiers of the same list, and a missing row simply means Unranked.
- **Save the whole list, not one move.** Each drop sends the list's full snapshot (`PUT /api/tier-lists/{id}/placements`) and the server replaces every placement in one transaction. A single move can change two tiers and renumber positions in both, so saving the full list is simpler and can never leave half a move saved. The list row is locked (`SELECT … FOR UPDATE`) during the replace so two saves can't interleave.
- **Shared sidebar, not a copy.** The Member sidebar (search, filter, Join Date groups, cards), the save indicator and the ordered, rollback-aware saver moved into `member-sidebar.js`, `member-board.css` and `_member_sidebar.html`, and both pages use them. A fix to the sidebar now lands on both pages.
- **Read the order from the DOM after a drop.** SortableJS has already moved the card when its `onEnd` fires, so the page reads the new order of the affected tiers straight from the DOM and then re-renders from state. That handles drops into a tier, reorders within a tier and moves between tiers with one code path.
- **Names unique regardless of case.** A unique index on `lower(name)` stops "Funniest" and "funniest" from both existing; the API turns the clash into a 409 with a readable message.
- **Validated on the server.** Tier names come from one `Literal` (`TierValue`), member IDs must be strings of digits that fit `BIGINT`, a Member can't appear twice, every ID must be a human Member (checked with one `= ANY(array)` parameter), and a list holds at most 5,000 placements, which keeps the single `INSERT` under asyncpg's 32,767-parameter limit.

**Consider:** Like the Member Timeline, there is no authentication and no live sync: the last save wins and another open tab won't update until it reloads. Departed Members can still be ranked (they're tagged "Left"), and bots can't be.

### Export PDF / PNG (Member Timeline & Tier List)

**What:** Both drag-and-drop pages have an **Export** dropdown: pick **PDF document** or **PNG image** and the file downloads straight away, named like `Tier List - Funniest - 2026-12-07.pdf` (or `.png`). The server builds it: `GET /tier-list/{id}/export.{pdf|png}` and `GET /members/export.{pdf|png}` render a print-only Jinja2 template (`templates/pdf/`) and turn it into a PDF with WeasyPrint. The Tier List PDF shows all seven tiers in their colours with ranks, avatars and names; the Member Timeline PDF lists each year that has a Year Status, with the Members under Active, Inactive and Not Relevant, their message counts for that year and their full notes. PDF pages are numbered; the PNG is one tall image at 2× resolution, easy to drop into a Discord chat.

**Why:**
- **Real text, a real download.** The browser's "print to PDF" needs an extra step in a dialog, and screenshot libraries (html2canvas + jsPDF) give blurry, unsearchable images. WeasyPrint lays out HTML and CSS as a print engine would, so text stays sharp and selectable, and the layout is ordinary HTML/CSS that can be tested.
- **Emoji and CJK names.** Several display names here use emoji, Japanese or Chinese characters. Simpler PDF libraries (ReportLab, jsPDF) only ship Latin fonts, while WeasyPrint uses the system's fonts with fallback. The Docker image installs Noto CJK and Noto Color Emoji. "Noto Color Emoji" is deliberately *not* named in the CSS font list: it also contains the digits 0-9 (for keycap emoji), and naming it made every number render with it.
- **The server never fetches what it's told to.** Avatar URLs come from the database, so before rendering the server downloads them itself, in parallel, only over HTTPS from `cdn.discordapp.com`, only images under 512 KB, at 128px, and embeds them as `data:` URIs. WeasyPrint's own fetcher is limited to `data:`, so a crafted URL can't make the server request anything else. A failed avatar falls back to the Member's initial.
- **The PDF matches the board.** Saves are optimistic, so before downloading the button waits for pending saves to finish (`saver.idle` / `saver.idleAll`). Names and notes are escaped by Jinja2's autoescaping, and rendering runs in a worker thread (`asyncio.to_thread`) so a large export doesn't block other requests.
- **One template, two formats.** WeasyPrint dropped PNG output, so a PNG is the same template laid out as one tall 200-inch page (the largest a PDF page can be) without the page footer, rendered to PDF, then rasterised with pypdfium2 (Chrome's PDF engine, a pip wheel with no system libraries). An empty `#export-end` element marks where the content ends; WeasyPrint reports its position, and the image is cropped just below it. pdfium isn't thread-safe, so rasterising holds a lock, and very tall images are scaled down to stay under 25 megapixels.
- **A dropdown, not two buttons.** The header stays tidy and the format choice reads as one action. The menu follows the ARIA menu-button pattern: arrow keys move between options, Escape closes it and returns focus to the button, and a click outside closes it.
- **File names in any language.** `Content-Disposition` carries an ASCII `filename` plus a UTF-8 `filename*` (RFC 6266), so a list called "Best 🐙" downloads with its real name; characters that aren't allowed in file names are replaced.

**Consider:** WeasyPrint needs Pango and the fonts, which add about 250 MB to the Docker image. The export date uses US/Pacific, like the hour-of-day charts; `tzdata` is installed because slim images have no time-zone database. Like the pages themselves, the export endpoints have no authentication, so they're rate-limited by design: at most 6 exports are in progress at once (more get a "busy, try again" 503) and at most 2 render at a time. A render keeps its slot until its thread really finishes, even if the browser gave up, because a cancelled `asyncio.to_thread` doesn't stop the thread. Each export re-downloads its avatars; a small cache would help if exports become frequent.

### Async Database Access

**What:** The bot uses `asyncpg` with SQLAlchemy's async sessions instead of synchronous database calls.

**Why:** discord.py is fully async — blocking the event loop with synchronous DB calls would freeze the bot for every message. Async sessions let database writes happen without blocking other events (like responding to commands).

**Consider:** Async code is harder to debug (stack traces are less obvious). SQLAlchemy's async API mirrors the sync one closely, but you need to be careful with session lifetimes — always use `async with` to ensure sessions are properly closed.

## Branch Strategy

- `main` — protected, no direct commits
- `feature/<name>` — all new work
- Conventional commits: `feat:`, `fix:`, `chore:`, `docs:`
