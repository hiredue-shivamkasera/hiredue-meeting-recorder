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
| `scripts/attendee-upstream.sh` | Lists Attendee upstream commits that touch Google Meet code since `ATTENDEE_COMMIT` and keeps one GitHub issue (label `attendee-upstream`) up to date. Runs every Monday from `.github/workflows/attendee-upstream.yml`; `--dry-run` prints the issue locally and writes nothing |

## Watching for Google Meet changes (v8)

Google Meet changes its page without notice, and a pinned Attendee that does not know the new page joins calls but never records (27 Oct to 26 Nov 2026). Two things now catch that:

- The daily Meet check (`glue/recorder_glue/canary.py`): at `CANARY_AT` (default `07:00` IST; `CANARY_ENABLED=false` turns it off) the glue makes a 15-minute `[no-rec] Recorder daily check` event on recorder@'s calendar with nobody invited, sends a bot into its Meet link and waits up to 10 minutes for `joined_recording`. It then makes the bot leave, deletes the bot's data in Attendee and deletes the event. A failure logs `recorder canary failed` at ERROR (alert on it in Grafana: Loki `{service_name="recorder-glue"} |= "recorder canary failed"`), emails the founders, and turns the Daily Meet check row on Health red. Founders can run it from Health with Run check now. Set `ATTENDEE_COMMIT` in the glue's env to have the failure email quote the pin.
- The weekly upstream check above, which says when Attendee has shipped a Meet fix to move to.

## Running the glue tests

```
cd glue && python3 -m venv .venv && .venv/bin/pip install -e '.[test]' && .venv/bin/pytest
```

## Deploying: storage CORS for Upload video

Upload video sends the file from the browser straight to the `recordings` container, so the storage account must accept cross-origin block uploads from the site. Run once per storage account, with the key read from `.secrets/secrets.json` into `$KEY`:

```bash
az storage cors add --services b \
  --account-name <AZURE_STORAGE_ACCOUNT_NAME> --account-key "$KEY" \
  --origins https://meetings.hiredue.com \
  --methods PUT GET HEAD OPTIONS \
  --allowed-headers "content-type,content-length,x-ms-blob-content-type,x-ms-blob-type,x-ms-version,x-ms-date,x-ms-client-request-id" \
  --exposed-headers "etag,x-ms-request-id,x-ms-version,content-length,date" \
  --max-age 3600
az storage cors list --services b --account-name <AZURE_STORAGE_ACCOUNT_NAME> --account-key "$KEY"
```

The browser gets a write link for one blob under `uploads/`, valid three hours. `/data/uploads/<id>/complete` copies the finished file to `uploaded/<recording id><ext>` inside the account and deletes the original, so the link can no longer change anything the site reads. Unfinished uploads are deleted after 24 hours.
