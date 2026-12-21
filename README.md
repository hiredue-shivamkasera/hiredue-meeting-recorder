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
| `scripts/google_oauth_bootstrap.py` | One-time: mints the account token for recorder@hiredue.com, and with `--youtube` the second, upload-only token for the channel that receives the videos (Shivam's channel since 2026-10-17; recorder@'s own channel was capped at 2 to 3 uploads a day while new). The Gmail invite watcher (`GMAIL_INVITE_WATCH=true`) has been live since 2026-12-21: recorder@ was re-consented with `gmail.readonly`, and a meet.new "Add people" invite sent a bot within about a minute. Meet's invite email has no Reply-To, so the watcher reads the inviter from the subject and the From display name, and acts only when both name the same address (PR #12) |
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

## Inside the admin panel

admin.hiredue.com/meeting-recorder shows these same pages in a frame (admin panel repo `hiredue-dev/hiredue-crm`). This app stays where it is: the CSP `frame-ancestors` lists `EMBED_ORIGINS` (default `https://admin.hiredue.com`), a framed page hides its own sidebar, tab bar and footer (`html[data-embed]`, set by `boot.js` before paint), and `app.js` posts `{type: "meeting-recorder:page", path, title}` to the parent after each load and each `replaceState`, so the admin address bar follows.

### Sign-in

People sign in once, at admin.hiredue.com, with Google (the admin Cognito pool `ap-south-1_LRq66WSxj`). Nobody signs in at meetings.hiredue.com, and Cloudflare Access no longer guards the glue: it covers only Attendee's own prefixes (`/accounts /admin /projects /schema /version`). The glue refuses every request without its own session.

```mermaid
sequenceDiagram
    participant Admin as admin.hiredue.com/meeting-recorder
    participant Embed as meetings.hiredue.com/auth/embed (frame)
    participant Glue as recorder-glue
    Admin->>Embed: iframe src /auth/embed?next=/r/bot_x
    Embed->>Admin: postMessage meeting-recorder:auth-needed
    Admin->>Embed: postMessage meeting-recorder:token (Cognito ID token)
    Embed->>Glue: POST /auth/session {token}
    alt token accepted
        Glue-->>Embed: 204 + __Host-mr_session cookie (token expiry + 10 min, at most 8 hours)
        Embed->>Glue: GET /r/bot_x with the cookie
    else token refused
        Glue-->>Embed: 401 or 403 {reason}
        Embed->>Admin: postMessage meeting-recorder:auth-failed {reason}
    end
```

- `POST /auth/session` checks the token's signature against the pool's keys, the issuer, the audience (`ADMIN_COGNITO_CLIENT_ID`), `token_use` = `id`, expiry, an @hiredue.com email, and that `hiredue_access` is `*` or contains `meetings`. It accepts calls only from the recorder's own origin. It sets `__Host-mr_session` (HttpOnly, signed with `SESSION_SECRET`: email, Google groups from `cognito:groups`, issue time, expiry) and `__Host-mr_who` (readable: email and expiry). The session ends 10 minutes after the admin token expires, and never later than 8 hours. The `__Host-` prefix stops any other hiredue.com host from setting or shadowing these cookies.
- The sign-in page reuses a session for the same email while it has more than 10 minutes left, and otherwise exchanges the token again. Lost admin access and Google group changes therefore reach the recorder within about an hour (Cognito ID tokens last one hour).
- Someone invited through a Google group address counts as invited: if a group on the invite is in their `cognito:groups`, they get every invitee right (watch, download, share, change access). Founders (`ADMIN_EMAILS`) can change access on every recording.
- A page request without a session goes to `/auth/embed?next=<path>`; a data request gets 401, and `app.js` then reloads through `/auth/embed`.
- A page opened on its own (`Sec-Fetch-Dest: document`, or `boot.js` for browsers that do not send it) goes to `ADMIN_URL/meeting-recorder/<path>`, so old meetings.hiredue.com links still work. Links the recorder sends out (Doc header, video description, the daily check's email) already point there.
- Signing out of the admin panel posts to `/auth/logout`, which clears both cookies. It accepts only the recorder's own origin and `EMBED_ORIGINS`.
- Public without a session: `/auth/*`, `/assets/*`, `/health`, `/speculation-rules.json` and `/attendee/webhook` (Attendee sends no cookie; the body is HMAC-signed).

### Sharing with a Google group

The watch page's Access dialog has "Share with a group". The list comes live from the Admin SDK Directory API (`GET /data/groups`, cached ten minutes), read as the service account `admin-groups-reader@hiredue-admin-auth`, which holds the Workspace "Groups Reader" admin role. The VM reaches it through Workload Identity Federation with its Azure managed identity, because the organisation blocks service-account keys. A refresh never holds up a page: the cached list is served while a background thread fetches a new one, and only the first load after a restart waits, for up to 3 seconds. A group grant is stored in `recording_access` as `group:<group email>`, and a person can open the recording when that group is in their `cognito:groups` at sign-in. If the credential file is missing or Google refuses, the picker says so and the rest of the dialog works.

### Settings

| Variable | Production value |
|---|---|
| `ADMIN_URL` | `https://admin.hiredue.com` (default) |
| `ADMIN_COGNITO_REGION` | `ap-south-1` (default) |
| `ADMIN_COGNITO_POOL_ID` | `ap-south-1_LRq66WSxj` (default) |
| `ADMIN_COGNITO_CLIENT_ID` | The admin web app's client id in that pool. Empty refuses every sign-in |
| `SESSION_SECRET` | A long random string (`openssl rand -hex 32`), from `.secrets/secrets.json` → `meeting_recorder.session_secret`. Empty refuses every sign-in; changing it signs everyone out |
| `GOOGLE_GROUPS_SA_KEY_FILE` | `/data/google-groups-reader.json`, the Workload Identity Federation config for the VM's Azure managed identity (not a key), copied into the glue's volume |
| `EMBED_ORIGINS` | `https://admin.hiredue.com` (default) |

`ACCESS_AUD` and `ACCESS_TEAM_DOMAIN` are gone.
