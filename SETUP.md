# Email + link setup (scheduled at 10PM, 5AM, 9AM, 12PM, 3PM Eastern)

Result: at each of those hours you get an email with the best windows and an **Open full report** button. The button opens the full interactive page (filters, hourly strip, heatmap, evidence) in any browser; each spot in the email deep-links to its detail view.

## Option A - GitHub Actions + GitHub Pages (no server to keep running)

1. Create a **personal** GitHub account/repo and push this folder to it (the folder contents are the repo root).
2. Repo → Settings → Pages → Source: **GitHub Actions**.
3. Create an email app password for a **personal** mailbox (Gmail: Google Account → Security → 2-Step Verification → App passwords).
4. Repo → Settings → Secrets and variables → Actions:
   
   * Secrets: `SURFCAST_SMTP_USER`, `SURFCAST_SMTP_PASS`, `SURFCAST_MAIL_TO`, `SURFCAST_CONTACT` (your email, for NWS etiquette); optional `REDDIT_CLIENT_ID`, `REDDIT_CLIENT_SECRET`
   * Variables: `SURFCAST_REPORT_URL` = `https://<your-user>.github.io/<repo>/`; optional `SURFCAST_SMTP_HOST` / `SURFCAST_SMTP_PORT` (defaults smtp.gmail.com / 587), `REDDIT_USER_AGENT`
5. Actions tab → surfcast → **Run workflow** to test now (ignores the hour guard). Then it runs on its own.

Notes

* GitHub cron is UTC-only; the workflow fires at every UTC hour that could be a target and `--only-at-et` skips the rest, so DST is handled.
* Scheduled runs can start several minutes late (occasionally much later); a run delayed past the top of the hour is skipped by the guard.
* GitHub pauses scheduled workflows on public repos after \~60 days without repo activity.
* GitHub Pages sites are **public** on free plans. Anyone with the URL can load it. Nothing secret is in the report, but know that.
* Camera archiving (`--capture`) needs persistent storage; the Actions runner is wiped each run. Use cron on a machine you own for that.

## Option B - your own machine / Pi / VM (cron)

```cron
CRON_TZ=America/New_York
0 22,5,9,12,15 * * *  cd ~/lake_erie_surf && SURFCAST_MAIL_TO=you@example.com SURFCAST_SMTP_USER=... SURFCAST_SMTP_PASS=... \
  SURFCAST_REPORT_URL=https://your.host/surf/ python run_surfcast.py --live --evidence --out /var/www/surf/index.html --notify
*/20 * * * *          cd ~/lake_erie_surf && python run_surfcast.py --capture
```

Serve `/var/www/surf` with any static host (nginx, Caddy, Netlify drop, S3).

## Try it without sending anything

`python run_surfcast.py --demo --report-url https://example.com/ --notify-preview preview.html`

## Field reports: tell the model what you actually saw

Every digest has a **Send a report** button, a **Report this spot** link on each card, and works with plain **Reply**. Write a few words (which beach, how big, how clean: "Hamburg, waist to chest, glassy at the north end") and/or attach photos. Optional labelled lines also work: `Spot:`, `Size: 3-4`, `Conditions:`, `Notes:`.

* **How it is picked up:** each scheduled run reads the last 3 days of mail in the sending Gmail inbox whose subject contains `SURFREPORT` or `Lake Erie surf` (read-only; nothing is marked read or deleted; other mail is never fetched). Same app password as sending. If Gmail IMAP is somehow off: Gmail → Settings → Forwarding and POP/IMAP.
* **Who counts:** only the addresses in `SURFCAST_MAIL_TO`, the SMTP user, your `SURFCAST_SUBSCRIBERS`, and an optional secret `SURFCAST_REPORT_SENDERS` (comma list). Mail whose headers show a failed DKIM/SPF/DMARC check is ignored.
* **What it does with it:** the report becomes evidence for that spot (agrees/contradicts the model), and the size you give is compared with the model's face height ("report said 2–4 ft vs model ~4.4 ft (0.7x)") in the spot's Evidence panel. The newest report for a spot is echoed in the next email. Reports age out after ~36 h of relevance.
* **Honest limits:** text is read with keyword rules (no AI). Photos are **not understood**: you get an uncalibrated whitewater reading plus EXIF time/GPS (GPS only guesses the beach when your words don't name one). A phone photo is not a fixed camera, so the photo only breaks a tie when your words say nothing. HEIC photos may be unreadable: send as JPEG.
* **Privacy:** the report page is public, so your report *text* (no name/address) appears in the spot's Evidence panel. **Photos are not published** unless you set the variable `SURFCAST_PUBLIC_PHOTOS` to `1`. Optional variables: `SURFCAST_REPORT_INBOX` (where the button sends; defaults to the SMTP user), `SURFCAST_IMAP_HOST`.
* **To update an existing GitHub repo:** re-upload the changed files (drag the project contents in again; GitHub overwrites same-named files). The workflow file needs no change unless you want the optional settings above: if so, edit `.github/workflows/surfcast.yml` on GitHub and add the four lines shown under `REDDIT_USER_AGENT`.

## NOAA wave guidance

The report and email show NOAA/NWS's forecast open-water wave height (from the NWS gridpoint forecast, itself driven by NOAA's Great Lakes WAVEWATCH III) beside the wind model's own open-water height. They are open-water numbers, so they read larger than the beach-face estimate. A big disagreement flags the hour and lowers confidence. By default NOAA does **not** change the score; to blend it in, run with `--tune noaa_weight=0.5` (add `--tune noaa_weight=0.5` to the `python run_surfcast.py` line in the workflow). If the NWS grid has no wave layer for a spot, the report's "Data issues" line says so and everything else carries on.

## Sharing the report and adding people to the emails

**Just the report:** send people the Pages URL. Anyone with it can open it (it is public). Deep links like `.../#spot=hamburg` open a specific spot.

**Adding recipients:** put a JSON list in the repo secret `SURFCAST_SUBSCRIBERS` (Settings → Secrets and variables → Actions). If it is set it replaces `SURFCAST_MAIL_TO`. Each person gets their **own** email (nobody sees anyone else's address) and can have their own filters:

```json
[
  {"email": "you@example.com", "name": "You"},
  {"email": "friend@example.com", "name": "Friend", "regions": ["New York"], "min_tier": "MARGINAL",
   "include_hunches": false, "hours": [5, 9], "quiet_if_none": true},
  {"email": "cle@example.com", "regions": ["Ohio"], "spots": ["edgewater", "lakewood"], "quiet_if_none": true}
]
```

* `regions`: NY / PA / Ohio / Ontario (or any part of a region name). Empty = all.
* `spots`: optional spot keys (see `--help`). `min_tier`: MESSY (everything), MARGINAL, or GO.
* `hours`: which of the scheduled Eastern hours (22, 5, 9, 12, 15) that person gets. Empty = all five.
* `quiet_if_none`: skip their email when nothing matches *their* filters. To add or remove someone: edit the secret. There is no self-serve sign-up or unsubscribe link yet. Never commit this list to a public repo. Only add people who've asked for it; Gmail caps sending at a few hundred messages a day.

