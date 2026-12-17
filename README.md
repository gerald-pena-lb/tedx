# Leaders Brands Speaker Agent (TEDx + PodMatch)

A Telegram agent that takes over the researcher role in the SOP "Sourcing podcast and TEDx opportunities for
authors": it finds TEDx stages on TED.com and podcast spots in PodMatch for author clients, does the outreach,
logs everything, and hands each opportunity to the client coordinator (Ally). Anette Liwanag owns the process.

## What it does

**Client files (memory).** One file per author: categories, one sheet/bio, book and product description,
endorsement email, preferred TEDx locations, travel range, schools (alumni ties), language, video intro, links.
Tell it in chat and it saves. Missing SOP inputs are flagged to Ally each morning. Closed clients stay on file.

**Every morning (08:00 Manila), per active author:**
- TEDx (Workflow A): reads the TED.com listing, keeps events 4 to 5 months out up to about 14 months, filters by
  the author's places (default United States), alumni ties and the SOP event-type rules (Standard/University yes,
  Youth only if adults organize, Salon ask, Women only for women authors, performance formats skipped). For top
  picks it opens the event page and website (or searches the web and confirms by location, date, theme) and collects
  theme, open form, deadline, contact, organizer + LinkedIn, mailing list. No site or contact = skipped. Picks go to
  the TEDx sheet (if Sheets is set up) and the group with Want / Skip.
- Podcasts (Workflow B): signs in to PodMatch in its own browser, reads the author's matches, searches by category,
  saves shows that pass the rules (active, English, fit, judged on reach and quality).
- Learns from Want/Skip taps.

**On Want:** TEDx with an open form goes to Ally with the deadline (the author applies personally). No form: General
Outreach email to the event's published address plus a to-do to message the organizer on LinkedIn and join the
mailing list. Podcast: duplicate check, then an endorsement as a PodMatch message (or email if the show lists one).
Drafting the application for the author only if the team asks (SOP fallback).

**Inbox (every 10 min, operations@leadersbrands.ae):** replies update the status and trigger the next SOP step
(open: get the link, tell Ally same day; closed: ask what they want; invitation: log it, tag Ally, draft the handoff
naming Ally with Ally CC'd). Bounces go on the do-not-send list. TEDx newsletters announcing speaker windows and
PodMatch invitation emails are picked up too.

**Rules in code:** every email, application and PodMatch message needs Approve (anyone in the group). Emails go
from operations@leadersbrands.ae and always CC Anette Liwanag. Never the same author to the same show twice;
shared/network addresses blocked; bounced addresses kept, never retried. Follow-ups only when research runs dry
(and 14+ days after the last email). Invitations count as delivered and are kept as evidence. Hosts are never
screened by nationality or name.

**Weekly (Monday):** this week's invitations, tagging Ally. **Episode live:** "Ally says X's episode is out" and it
finds and logs the link. **Close:** "close Jane's project" (approval) stops searches and archives the full file.

Can't do (posts a to-do instead): web forms, mailing list sign-ups, LinkedIn/Facebook/Instagram messages, YouTube
email reveal, CAPTCHAs, the author's video intro.

## Setup (Railway)
1. @BotFather: /newbot, copy the token, add the bot to the team group, turn Group Privacy off.
2. operations@leadersbrands.ae: 2-step verification on, create an App Password.
3. Railway: Deploy from GitHub > gerald-pena-lb/tedx. Add a Volume at /data. Variables (see .env.example):
   TELEGRAM_BOT_TOKEN, ANTHROPIC_API_KEY, EMAIL_PASSWORD, PODMATCH_EMAIL, PODMATCH_PASSWORD, COORDINATOR_TELEGRAM.
4. The bot starts in setup mode. Send /chatid in the group and privately, add TELEGRAM_TEAM_CHAT_ID and TELEGRAM_OWNER_ID, and Railway redeploys.
5. /selftest in the group. If PodMatch asks for a code, the agent asks in the group; reply with it.
6. Paste the three templates (General Outreach, TEDx follow-up, podcast endorsement) and name them.
7. Add the first author, then /scan.

Google Sheets (optional): service account shared as Editor on the Universal Tracker and Podcast Report, JSON key in
GOOGLE_SERVICE_ACCOUNT_JSON. The tracker must be a Google Sheet, not an uploaded .xlsx.
