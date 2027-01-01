# PersonifyHealthRewards

Automated daily rewards and tracker runner for `app.personifyhealth.com` (Personify Health). Runs Chromium via Playwright inside Docker with a persistent browser profile, on-demand noVNC login for SSO/2FA, randomized cron scheduling, and Discord webhook notifications.

## Features

- **Persistent Browser Session:** Stores Chromium cookies, `localStorage`, and profile state in `./data/browser_profile` so every run looks like the same computer.
- **On-Demand noVNC Login:** Sign in through your browser (`http://<server-ip>:6080/vnc.html`) whenever needed—supports corporate SSO, CAPTCHA, and 2FA.
- **Easy-to-Edit Config (`./data/config.yaml`):** Selectors and tracker rules live in YAML so you can adapt to site changes without editing Python code.
- **Portal Discovery (`--discover`):** Captures full-page screenshots and lists visible headings, buttons, and `data-testid`s to help you tune `config.yaml`.
- **Activities:** Daily Cards, Healthy Habits / Trackers (`yes` / `no` / `skip` rules), Quizzes / Trivia, and Journeys.
- **Randomized Scheduling & Discord Alerts:** Built-in `cron` with optional `SCHEDULE_WINDOW_START` + `SCHEDULE_JITTER_MINUTES`, plus Discord webhook summaries and screenshot alerts if your session expires.

---

## Quick Start

1. **Create your `.env` file:**
   ```bash
   cp .env.example .env
   ```
   Edit `.env` to set your `TZ`, schedule (`CRON_SCHEDULE` or `SCHEDULE_WINDOW_START`), and optional `DISCORD_WEBHOOK_URL`.

2. **Build the image:**
   ```bash
   docker compose build
   ```

3. **Sign in for the first time (noVNC):**
   ```bash
   docker compose run --rm --service-ports personify --login
   ```
   Open `http://<your-server-ip>:6080/vnc.html` in your browser, sign in to `app.personifyhealth.com` (including any SSO/2FA), and wait a few seconds after the dashboard loads. The container will save the session and exit automatically.

4. **Discover & tune your trackers (recommended):**
   ```bash
   docker compose run --rm personify --discover
   ```
   Review the printed elements and screenshots in `./data/screenshots/`, then customize `./data/config.yaml` (e.g., which trackers to mark `yes` or `no`).

5. **Test with a dry run or manual run:**
   ```bash
   docker compose run --rm personify --dry-run --force
   docker compose run --rm personify --force
   ```

6. **Start the scheduled background container:**
   ```bash
   docker compose up -d
   ```

---

## Useful Commands

- **View live logs:**
  ```bash
  docker compose logs -f
  ```
- **Re-authenticate if your session expires:**
  ```bash
  docker compose run --rm --service-ports personify --login
  ```
- **Force a manual run today:**
  ```bash
  docker compose run --rm personify --force
  ```

---

## Environment Variables

| Variable | Description | Default |
| :--- | :--- | :--- |
| `TZ` | Container timezone for cron and daily reset checks | `America/New_York` |
| `CRON_SCHEDULE` | Cron expression for daily runs (ignored if `SCHEDULE_WINDOW_START` is set) | `0 9 * * *` |
| `SCHEDULE_WINDOW_START` | Daily randomized start time in 24h `HH:MM` format | `09:30` |
| `SCHEDULE_JITTER_MINUTES` | Random jitter (`±` minutes) around `SCHEDULE_WINDOW_START` | `15` |
| `RUN_ON_START` | Run immediately on container startup (`true`/`false`) | `false` |
| `DISCORD_WEBHOOK_URL` | Discord webhook URL for summaries and failure screenshots | *(empty)* |
| `NOVNC_PORT` | Host port for the on-demand noVNC login UI | `6080` |
| `NOVNC_PUBLIC_URL` | Base URL sent in Discord error alerts to open the live browser | `http://192.168.1.2:6080` |
| `MANUAL_ASSIST_ENABLED` | Pause on any error and expose on-demand noVNC with Resume/Skip/Abort buttons | `true` |
| `MANUAL_ASSIST_TIMEOUT_MINUTES` | How long to wait during manual assist before aborting and closing VNC | `15` |
