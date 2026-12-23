# assistant

A local web app that turns meeting notes into one list of TODOs.

- Paste notes into a meeting. Claude extracts the TODOs, with owner and deadline, and saves them.
- The main page shows your open TODOs. Filter by tag, owner or status, or add one by hand.
- Meetings can belong to a series (e.g. a 1:1), which shows its TODOs and the full notes of every occurrence.
- TODOs inherit their meeting's tags, and can be changed afterwards. Each tag gets a random colour that you can change on the Tags page.
- Click a TODO to add dated notes on how it is going. Hover over the note icon in the list to read the latest one.
- Each TODO has a low, medium or high priority; click its icon to change it. New ones are medium.
- TODOs without a deadline get one 14 days after they are added. Change this under **Settings > Default deadline**.
- **Timeline** on the TODOs page shows the deadlines of the next three months.
- **PDF** on the TODOs page opens a version of the filtered list to save and share. Progress notes are left out unless you include them.
- New TODOs are checked against your open ones, and those that look like the same task get a **Duplicate?** mark. Open one
  to see which TODO it resembles, then delete one of them or select **Not a duplicate**, which is remembered.
  **Find duplicates** on the TODOs page checks all open TODOs again.
- Drag a TODO by its text onto another to merge it into that one. The one you drop
  on stays, with a title Claude writes to cover both, the earlier deadline, the higher priority, both TODOs' tags and
  progress notes, and a note saying what was merged into it. It is open if either was. **Undo** brings both back.

## Run

Requires [uv](https://docs.astral.sh/uv/).

```sh
cp .env.example .env        # then set ASSISTANT_USER_NAME
uv run assistant            # http://127.0.0.1:8000
```

### Claude

By default the app reaches Claude through your Claude subscription: it runs the `claude` command
([Claude Code](https://code.claude.com)) with no tools, so it needs Claude Code installed and signed in with your claude.ai
account (run `claude`, then `/login`). Each set of notes counts towards your plan's usage limits, and there is no API bill.
If you hit a limit, the meeting keeps its notes and shows the error; select **Retry** later.

Each set of notes takes two requests: one extracts the TODOs, and a smaller one (low effort) looks for duplicates among
the open TODOs. If the duplicate check fails, the TODOs are still saved; use **Find duplicates** later.

Each merge is one small request (low effort) for the merged title. If it fails, the TODOs are merged anyway and the
title of the one you dropped on is kept.

To use an API key instead, set `ASSISTANT_CLAUDE=api` and `ANTHROPIC_API_KEY` in `.env`.

While the code is being changed, use `uv run assistant --dev`, which restarts by itself after each change.

Settings come from `.env`, and all data is in `data/assistant.db`. To back it up, stop the app and copy that file.

To keep work and personal separate, use two copies of this folder, each with its own `.env` and `ASSISTANT_PORT`.

## Integrations

The **Settings** page has two sections: **Integrations** and **AI assistant** (Claude). Each integration has its own page, where you can turn it on or off. The **Sync**
button at the top imports from every integration that is active and connected.

Claude and each integration show a light: green (working: the last test request succeeded), red (not connected or not
working, with the reason), or grey (off, or not set up).

After changing `.env`, select **Reload settings from .env** on that page. Only a new port needs a restart.

### Zoom

Imports Zoom's AI summary of each meeting **you host**; Zoom's API does not offer summaries of meetings hosted by
others. It requires a paid Zoom plan (Pro or higher) with "Meeting Summary with AI Companion" turned on. A free
account can connect, but not import summaries.

**Create the Zoom app** (private, no need to publish it)

1. Sign in to [marketplace.zoom.us](https://marketplace.zoom.us/) with the account that hosts your meetings.
2. Select **Developer** in the lower left, then **Develop > Build an app > General app > Create**. If Developer is
   missing, ask your Zoom admin for the "Zoom for developers" role.
3. On **Basic Info**, name the app and choose **User-managed**.
4. Under **App Credentials**, turn on **Use Public Client OAuth**.
5. Under **OAuth information**, enter `http://127.0.0.1/zoom/callback` as the **PKCE OAuth Redirect URL** and in the
   **OAuth allow lists**, exactly as written.
6. On **Scopes**, add `meeting:read:list_summaries` and `meeting:read:summary`.

**Connect it**

1. Copy the **Public Client ID** for **Development**. Zoom shows two IDs: the one labelled just "Client ID", next to the
   Client Secret, is the wrong one and fails with "Invalid redirect (4,700)".
2. Add it to `.env`: `ZOOM_CLIENT_ID=your-public-client-id`
3. Select **Reload settings from .env** on the Settings page, open Zoom, and select **Connect Zoom**, then **Sync**.
   The first sync covers the last 7 days unless you pick another date.

**If something goes wrong**

- *Invalid redirect (4,700)*: check the address (no `localhost`, port, or final slash) and that you copied the *Public* Client ID.
- *The regular OAuth Redirect URL field requires HTTPS*: enter a placeholder such as `https://example.com`. It is not used.
- *A meeting is missing*: only meetings you host, with a summary, can be imported. Try an earlier date.

**Work accounts with Okta or another single sign-on (SSO)**

The assistant needs no Okta settings. You sign in on Zoom's own page in your browser, so choose **SSO** there, enter your
company's Zoom domain, and continue through Okta as usual. The assistant never sees your password. (This has not been
tested with an Okta account yet.)

What you may need from your Zoom admin:

- The "Zoom for developers" role, to create the app **in your work account**. Expect to need a separate app there, with its
  own Public Client ID.
- Approval of the app, if your company requires it. It is user-managed and only uses the two read scopes above.
- A plan with AI meeting summaries on, and the account setting "Only share meeting summaries by email" off.
- Permission to store meeting summaries on your computer and process them with Anthropic's Claude.

For work, use a separate copy of this folder, with its own `.env` and port, to keep the data apart from your personal one.

**Good to know**

When a meeting repeats, its occurrences are grouped in a series and get the previous one's tags.
The Zoom sign-in is stored in `data/zoom-token.json`, readable only by your user.

To try it without a paid account, run a simulated Zoom with sample meetings and a temporary database
(extraction uses your real Claude): `uv run python -m tests.demo_zoom`

## Mac Dock app

```sh
macos/install.sh    # creates ~/Applications/Assistant.app
open ~/Applications # drag Assistant to the Dock
```

Clicking it starts the assistant and opens the page; quitting it stops the server. If you move this folder, run the script again. The log is `~/Library/Logs/assistant.log`.

## Privacy

Data stays in the local database, except that the notes you add, with the meeting's title, date
and attendees and your name, are sent to Claude (through Claude Code or the API). The duplicate check also sends the
text, owner and deadline of every open TODO, with its meeting's title and date, including TODOs you typed yourself.
Progress notes are not sent. Merging two TODOs sends their two texts. The app has no login and only listens on this
machine.

## Start again

**Settings > Danger zone** deletes all meetings, notes, TODOs, series and tags, and disconnects Zoom. It keeps `.env` and, unless you untick it, saves a backup in `data/`.
To restore a backup, quit the assistant, replace `data/assistant.db` with a copy of the backup file, and open it again. Zoom needs connecting again.

## Code

| File | Purpose |
|---|---|
| `assistant/web.py` | Pages and forms |
| `assistant/service.py` | Processes a saved note; every importer calls this |
| `assistant/zoom.py` | Zoom sign-in and API |
| `assistant/sync.py` | Background Zoom import |
| `assistant/health.py` | Status lights |
| `assistant/extract.py` | Prompt and Claude call |
| `assistant/duplicates.py` | Prompt that finds duplicate TODOs |
| `assistant/merge.py` | Prompt that writes a merged TODO's title |
| `assistant/db.py` | SQLite schema and queries |
| `assistant/display.py` | Colours, friendly dates and grouping |
| `assistant/config.py` | Settings from `.env` |

Run the tests with `uv run pytest`. They never call Claude. GitHub also runs them on every push to `main` and on pull requests.

Ideas for later are in [IDEAS.md](IDEAS.md).
