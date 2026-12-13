# District.in Ticket Tracker (`ntfy` Mobile Alerts)

Tracks **V Celluloids V EPIQ (Sullurpeta)** **Rakki Cinemas OMR (Kelambakkam)** and **Vettri Theatres RGB Laser (Chrompet)** on District (`district.in`), with automatic discovery for **PVR XB Mall / PVR Velachery**, and sends push notifications to your phone via **ntfy** when matching tickets become bookable (default: `"doomsday"`).

A separate **BookMyShow checker** (`bms_tracker.py`) watches **Rakki Cinemas OMR**, **GK Cinemas (Porur)**, **SB Cinemas (Poonamallee)** and **Rohini Silver Screens (Koyambedu)**. It is independent of the District tracker (see [BookMyShow tracker](#bookmyshow-tracker)).

## Current GitHub tracker

The Python tracker reads District's anonymous cinema APIs at `api.edition.in`, the same APIs used by its website. This avoids the HTTP 403 responses that GitHub runners receive from the public HTML pages. No additional Python packages or account login are required.

It checks every listed show date, watches for PVR XB Mall / PVR Velachery naming variations, and excludes the existing Grand Mall. The current cron-job.org setup dispatches GitHub runs about every three minutes; the workflow also retains GitHub's five-minute schedule as a backup. Scheduling and runner delays can increase the interval.

`TICKETS OPEN` requires a matching movie session with available seats or an open booking status. Sold-out, disabled, and unknown-availability sessions do not trigger the ticket alarm and are not marked as notified, so a listed session can still raise an alert when booking later opens. The separate `NEW THEATRE LIVE` alert means the matching theatre has appeared, and does not mean Doomsday tickets are available there yet.

Failed fetches, missing API fields, and failed notifications now make the workflow fail instead of reporting success with no data. Successful notifications are saved even when another check fails, so the next run does not repeat those alerts. A missing `NTFY_TOPIC` secret also fails the check.

To test the complete GitHub-to-phone path, open **Actions → District Ticket Tracker → Run workflow**, enable **test_notify**, and run it. The clearly labeled dummy alert includes `TICKETS OPEN` in both title and body so it exercises the real MacroDroid alarm trigger. Test alerts do not change the tracked show state.

Run the regression checks locally with `python -m unittest discover -s tests -v`.

## Project layout

| Path | Purpose |
|---|---|
| `tracker.py`, `config.json` | District tracker, state in `seen_shows.json` |
| `bms_tracker.py`, `bms_config.json` | BookMyShow tracker, state in `bms_seen.json` (git-ignored) |
| `.github/workflows/track.yml` | Scheduled District run on GitHub Actions |
| `.github/workflows/check-bookmyshow.yml` | Manual connectivity check for BookMyShow from GitHub runners (Windows and macOS) |
| `cloudflare-worker/` | Optional 1-minute Cloudflare Worker (single theatre) |
| `tests/` | Unit tests for both trackers |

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

### Local backup loop (District)

To run a second, local copy alongside GitHub without clashing with the `seen_shows.json` that GitHub commits, use a config that points at a different, git-ignored state file (for example `.diagnostics/local_config.json` with `"state_file": "local_seen.json"`):

```powershell
$env:NTFY_TOPIC="<your-topic>"; python tracker.py --config .diagnostics/local_config.json
```

GitHub and the local loop track alerts separately, so one show can alert twice. The loop only runs while the PC is on, awake and online (set Windows sleep to "Never" when plugged in).

---

## BookMyShow tracker

`bms_tracker.py` checks BookMyShow's public showtime API (`/api/v3/mobile/showtimes/byvenue`) for each venue in `bms_config.json`, across every date BookMyShow currently has open.

- **Venues:** Rakki `RAKK`, GK Cinemas Porur `GKCP`, SB Cinemas Poonamallee `SBTR`, Rohini Koyambedu `RSSC`. To add a venue, copy the code from its BookMyShow URL (`.../buytickets/<CODE>/<date>`) into `venues`.
- **Matching:** movie title contains a `movie_keywords` entry (default `doomsday`), any language.
- **Bookable:** the show's status is available or fast filling and it has not passed its booking cutoff. Sold-out or closed shows are not marked as notified, so they can still alert if booking opens later.
- **Alerts:** same ntfy topic, titled `TICKETS OPEN: <movie> @ <venue> (BookMyShow)`, so the same MacroDroid trigger works. One alert per show.
- **Failures:** a failed venue fetch or notification is logged, retried next cycle, and does not affect other venues or the District tracker.
- **Independent of District:** separate config, state file and process. It only reuses the ntfy sender from `tracker.py`.

```powershell
pip install curl_cffi==0.13.0           # needed to get past BookMyShow's bot checks
python bms_tracker.py --list-current   # Print current shows at each venue
$env:NTFY_TOPIC="<your-topic>"; python bms_tracker.py   # Poll about every 60 seconds
```

**Limitations:** it currently runs locally only. BookMyShow blocks ordinary scripts and the standard GitHub Ubuntu runner may be blocked, so it is not part of the scheduled GitHub workflow. The API is undocumented and could change or start blocking requests.

---

## Phone alarm (MacroDroid)

Alerts arrive through the `ntfy` app. To sound an alarm, create a MacroDroid macro with a **Notification Received** trigger for the ntfy app and match text from the notification **body** (for example `Doomsday` or `TICKETS OPEN`). Title-only matching may not fire. Give MacroDroid notification access and unrestricted battery use, and set the sound action to the alarm volume stream.

---

## Tests

```powershell
python -m unittest discover -s tests -v
```
