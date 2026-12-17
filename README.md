# Leaders Brands Speaker Agent (TEDx + podcasts)

A Telegram agent that finds TEDx stages and podcast guest spots for Leaders Brands author clients,
learns what the team wants for each client, drafts applications, emails organizers (always CCing the
Head of Operations), tracks every application, and archives a client's file when the project closes.

## What it does

- **Client memory**: keeps a file per author: bio, book, topics, talk ideas, where they live and will
  speak, preferences, links. Tell it things in chat and it saves them. Closed clients stay on file.
- **Morning search** (default 08:00 Manila): reads the ted.com TEDx event list, filters by each client's
  dates, places and event types, ranks with Claude, finds each event's speaker application link and
  contact, then searches podcasts (Listen Notes + PodMatch). Posts the picks in the team group with
  **Want / Skip** buttons.
- **Learns the team's taste**: every few Want/Skip taps it updates a "learned" note on the client and
  uses it in later rankings.
- **Applications**: on Want, it researches the event and drafts the full application.
  - Event takes email applications: it emails them after someone taps **Approve**.
  - Event uses a web form: after approval it posts the answers and link, the team submits, then taps
    **Mark submitted**.
- **Email**: every send needs Approve from anyone in the team chat. The Head of Operations (Anette Liwanag) is CC'd on
  every email in code (`mailer.with_ops_cc`), not by the model. It reads replies, updates the status
  (pending / accepted / declined) and posts a summary. No reply after 10 days: it drafts a follow-up
  for approval (max 2).
- **Asks for help**: anything it can't do (web forms, CAPTCHAs, PodMatch messages, missing info) is
  posted in the group as a clear to-do.
- **Status**: "what's pending for Jane?", "what got turned down?", or `/status Jane`.
- **Close**: "close Jane's project" (needs approval). Stops searches, writes the full file (profile,
  every opportunity, history, emails) to `/data/archive/`, and keeps it in the database.

Statuses: suggested, wanted, skipped, applying, applied, pending, accepted, declined, no_response, withdrawn.

## PodMatch

PodMatch has no public API, so there are two paths:
1. **Inbox (main)**: PodMatch match and message emails that reach the agent's mailbox are read and
   turned into podcast suggestions. Set each client's PodMatch notification email to (or forward it to)
   the agent mailbox.
2. **Browser login (backup)**: with `PODMATCH_ACCOUNTS` set, it signs in to the client's PodMatch guest
   account and reads the matches page. If PodMatch asks for a code or CAPTCHA, the team has to do that
   step. Messaging hosts inside PodMatch is left to the team.

Listen Notes (`LISTENNOTES_API_KEY`, listennotes.com/api) adds topic search across active podcasts.

## Setup (Railway, same as foxxy)

1. Create a new bot with @BotFather. Add it to the team group, send `/chatid` there for the group id,
   and send it `/chatid` in a private chat for your user id.
2. Mailbox: the agent sends from operations@leadersbrands.ae (`EMAIL_ADDRESS`). On Google Workspace turn on 2-step verification for
   that account and create an App Password for `EMAIL_PASSWORD`.
3. Railway: New project > Deploy from GitHub > `gerald-pena-lb/tedx`. Add a Volume mounted at `/data`.
   Paste the variables from `.env.example`.
4. In the group, run `/selftest`. It checks ted.com reading, email login and keys.
5. Add your first client: "New client: Jane Doe, author of ... ". Then `/scan` to run a search right away.

Run locally: `pip install -r requirements.txt && python -m playwright install chromium`, copy
`.env.example` to `.env`, then `python -m tedx_agent.bot`. Tests: `pytest`.
