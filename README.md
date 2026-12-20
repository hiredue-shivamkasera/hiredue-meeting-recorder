# hiredue-meeting-recorder

Records HireDue's Google Meet calls with a self-hosted [Attendee](https://github.com/attendee-labs/attendee) bot and writes a transcript and notes for each one. The team watches the recording and reads the notes on meetings.hiredue.com; the MP4 plays straight from the Azure Blob container Attendee writes to. Uploading to YouTube, making a Google Doc and sharing the MP4 through a Drive link happen only when someone presses the button on the recording's page.

The plan, decisions, test plan and runbook live in the docs repo: `docs/meeting-recorder/IMPLEMENTATION-PLAN.md` (wiki page "Meeting recorder implementation plan").

## Layout

| Path | What |
|---|---|
| `docker-compose.yml` | Attendee (app, worker, scheduler), Postgres, Redis, Caddy and the glue service on one VM |
| `caddy/Caddyfile` | Port 80 reverse proxy. TLS terminates at Cloudflare |
| `glue/` | `recorder-glue`, the FastAPI service behind meetings.hiredue.com: turns Attendee webhooks into notes, serves the recordings, and runs the YouTube, Doc and Drive actions on request |
| `scripts/render-env.sh` | Builds the three `.env` files and `.pg_password` from `.secrets/secrets.json`. Never commit the output |
| `telemetry/` | Alloy config that ships every container's logs and the VM's CPU, memory, disk and load to `obs.hiredue.com`, plus the script that keeps its Cognito token fresh. In Grafana: Loki `{service_name="recorder-glue"}` (or any other Compose service name with the `recorder-` prefix) and Mimir `{service_name="meeting-recorder-vm"}`. Alert rules live in `hiredue-platform/stack/grafana/provisioning/alerting/alerts.yaml`, group `meeting-recorder` |
| `scripts/google_oauth_bootstrap.py` | One-time: mints the account token for recorder@hiredue.com, and with `--youtube` the second, upload-only token for the channel that receives the videos (Shivam's channel since 2026-10-17; recorder@'s own channel was capped at 2 to 3 uploads a day while new). Account tokens minted before 2026-12-20 lack `gmail.readonly`, which `GMAIL_INVITE_WATCH=true` needs: rerun it without `--youtube` as recorder@, then `scripts/render-env.sh` and restart `recorder-glue`. The watcher's sender and subject rules are a guess, because Google does not document Meet's invite email: after the first real invite, pin `MEET_SENDERS` and `INVITE_SUBJECT_RE` in `glue/recorder_glue/gmail_invites.py` to the sender and subject it actually used (Loki `{service_name="recorder-glue"} \|= "gmail"` shows them) |
| `scripts/connect_calendar.py` | One-time, after the bootstrap: registers recorder@'s calendar with Attendee and stores the calendar id |
| `scripts/google_setup.py` | One-time, after the bootstrap: creates the YouTube playlist and the Drive folder and stores their ids |
| `scripts/deploy.sh` | Pulls, builds and restarts outside meeting hours |
| `ATTENDEE_COMMIT` | The upstream commit the image is built from |

## Running the glue tests

```
cd glue && python3 -m venv .venv && .venv/bin/pip install -e '.[test]' && .venv/bin/pytest
```
