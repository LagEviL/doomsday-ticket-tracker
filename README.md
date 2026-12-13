# District.in Ticket Tracker (`ntfy` Mobile Alerts)

Tracks **V Celluloids V EPIQ (Sullurpeta)** and **Rakki Cinemas OMR (Kelambakkam)** on District (`district.in`), with automatic discovery for **PVR XB Mall / PVR Velachery**, and sends push notifications to your phone via **ntfy** when matching tickets become bookable (default: `"doomsday"`).

## Current GitHub tracker

The Python tracker reads District's anonymous cinema APIs at `api.edition.in`, the same APIs used by its website. This avoids the HTTP 403 responses that GitHub runners receive from the public HTML pages. No additional Python packages or account login are required.

It checks every listed show date, watches for PVR XB Mall / PVR Velachery naming variations, and excludes the existing Grand Mall. The current cron-job.org setup dispatches GitHub runs about every three minutes; the workflow also retains GitHub's five-minute schedule as a backup. Scheduling and runner delays can increase the interval.

`TICKETS OPEN` requires a matching movie session with available seats or an open booking status. Sold-out, disabled, and unknown-availability sessions do not trigger the ticket alarm and are not marked as notified, so a listed session can still raise an alert when booking later opens. The separate `NEW THEATRE LIVE` alert means the matching theatre has appeared, and does not mean Doomsday tickets are available there yet.

Failed fetches, missing API fields, and failed notifications now make the workflow fail instead of reporting success with no data. Successful notifications are saved even when another check fails, so the next run does not repeat those alerts. A missing `NTFY_TOPIC` secret also fails the check.

To test the complete GitHub-to-phone path, open **Actions → District Ticket Tracker → Run workflow**, enable **test_notify**, and run it. The clearly labeled dummy alert includes `TICKETS OPEN` in both title and body so it exercises the real MacroDroid alarm trigger. Test alerts do not change the tracked show state.

Run the regression checks locally with `python -m unittest discover -s tests -v`.

Includes **three ways to run**:
1. **Cloudflare Workers** — 24/7 every **1 minute**, free, no credit card, PC can be off.
2. **GitHub Actions** — 24/7 every **5–15 minutes**, free, browser-only setup, PC can be off.
3. **Local Python** — every **45 seconds** while your PC is on.

---

## Step 1: Set Up Mobile Notifications (`ntfy`)

1. Install **ntfy** on your phone ([Android](https://play.google.com/store/apps/details?id=io.heckel.ntfy) / [iOS](https://apps.apple.com/app/ntfy/id1625396347)).
2. Tap **+** and subscribe to a private topic name (for example: `Doomsday_alerts_8492`).
   - Add a few random digits so nobody else guesses the topic on `ntfy.sh`.
   - On Android, disable battery optimization for `ntfy`.

---

## Option A: Deploy to Cloudflare Workers (Recommended — 1-Minute Cron)

Requires Node.js (already installed) and a free Cloudflare account (no card needed).

```powershell
cd cloudflare-worker
npm install
npx wrangler login
npx wrangler kv namespace create SEEN_KV
```

1. Copy the `id` printed by `kv namespace create` into [cloudflare-worker/wrangler.toml](cloudflare-worker/wrangler.toml) replacing `REPLACE_WITH_KV_NAMESPACE_ID`.
2. Set your private `ntfy` topic as a Cloudflare secret:
   ```powershell
   npx wrangler secret put NTFY_TOPIC
   ```
3. Deploy the Worker:
   ```powershell
   npx wrangler deploy
   ```
4. Test it in your browser using the deployed `workers.dev` URL:
   - `https://<your-worker>.workers.dev/test-notify` → sends a test alert to your phone.
   - `https://<your-worker>.workers.dev/check` → runs a live check on District right now and returns JSON (`totalShows`, `sessionDates`, `matchedCount`).

After deploying, the `[triggers] crons = ["* * * * *"]` schedule runs automatically every minute.

---

## Option B: Deploy to GitHub Actions (Backup — 5–15 Minute Cron)

1. Create a **public** GitHub repository and push this folder (`TicketBooking`) to it.
   - *(Public repos get unlimited free Actions minutes. Do **not** put your private `ntfy` topic in `config.json` if the repo is public — use GitHub Secrets below.)*
   - Edit `config.json` to a placeholder topic before pushing if making the repo public.
2. On GitHub, go to **Settings → Secrets and variables → Actions → New repository secret**:
   - Name: `NTFY_TOPIC`
   - Value: your private `ntfy` topic (e.g., `Doomsday_alerts_8492`)
3. Go to **Actions → District Ticket Tracker → Run workflow** to trigger a manual test run.

The workflow in [.github/workflows/track.yml](.github/workflows/track.yml) runs automatically on schedule and commits `seen_shows.json` back only when a new match is notified.

---

## Option C: Run Locally on Your PC

```powershell
python tracker.py --test-notify   # Send a test alert to your phone
python tracker.py --list-current  # Print all shows currently listed
python tracker.py                 # Poll every ~45 seconds
```
