# hiredue-meeting-recorder

Records HireDue's Google Meet calls with a self-hosted [Attendee](https://github.com/attendee-labs/attendee) bot, uploads the video to the HireDue Team YouTube channel, and writes transcript plus notes to a Google Doc in Drive.

The plan, decisions, test plan and runbook live in the docs repo: `docs/meeting-recorder/IMPLEMENTATION-PLAN.md` (wiki page "Meeting recorder implementation plan").

## Layout

| Path | What |
|---|---|
| `docker-compose.yml` | Attendee (app, worker, scheduler), Postgres, Redis, Caddy and the glue service on one VM |
| `caddy/Caddyfile` | Port 80 reverse proxy. TLS terminates at Cloudflare |
| `glue/` | `recorder-glue`, the FastAPI service that turns Attendee webhooks into YouTube uploads, Docs and emails |
| `scripts/render-env.sh` | Builds the two `.env` files on the VM from `.secrets/secrets.json`. Never commit the output |
| `scripts/google_oauth_bootstrap.py` | One-time: mints the refresh token for recorder@hiredue.com |
| `scripts/deploy.sh` | Pulls, builds and restarts outside meeting hours |
| `ATTENDEE_COMMIT` | The upstream commit the image is built from |

## Running the glue tests

```
cd glue && python3 -m venv .venv && .venv/bin/pip install -e '.[test]' && .venv/bin/pytest
```
