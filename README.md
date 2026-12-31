# hiredue-meeting-recorder

Records HireDue's Google Meet calls with a self-hosted [Attendee](https://github.com/attendee-labs/attendee) bot and writes a transcript and notes for each one. The team watches the recording and reads the notes on meetings.hiredue.com; the MP4 plays straight from the S3 bucket Attendee writes to. Uploading to YouTube, making a Google Doc and sharing the MP4 through a Drive link happen only when someone presses the button on the recording's page.

The plan, decisions, test plan and runbook live in the docs repo: `docs/meeting-recorder/IMPLEMENTATION-PLAN.md` (wiki page "Meeting recorder implementation plan").

## Layout

| Path | What |
|---|---|
| `docker-compose.yml` | Attendee (app, worker, scheduler), Postgres, Redis, Caddy, the glue service and the transcriber on one EC2 instance |
| `caddy/Caddyfile` | HTTPS from Cloudflare only, which has to show our certificate |
| `glue/` | `recorder-glue`, the FastAPI service behind meetings.hiredue.com: turns Attendee webhooks into notes, serves the recordings, and runs the YouTube, Doc and Drive actions on request |
| `scripts/render-env.sh` | Builds the three `.env` files and `.pg_password` from `.secrets/secrets.json`. Never commit the output |
| `telemetry/` | Alloy config that ships every container's logs and the VM's CPU, memory, disk and load to `obs.hiredue.com`, plus the script that keeps its Cognito token fresh. In Grafana: Loki `{service_name="recorder-glue"}` (or any other Compose service name with the `recorder-` prefix) and Mimir `{service_name="meeting-recorder-vm"}`. Alert rules live in `hiredue-platform/stack/grafana/provisioning/alerting/alerts.yaml`, group `meeting-recorder` |
| `scripts/google_oauth_bootstrap.py` | One-time: mints the account token for recorder@hiredue.com, and with `--youtube` the second, upload-only token for the channel that receives the videos (Shivam's channel since 2026-10-17; recorder@'s own channel was capped at 2 to 3 uploads a day while new). The Gmail invite watcher (`GMAIL_INVITE_WATCH=true`) has been live since 2026-12-21: recorder@ was re-consented with `gmail.readonly`, and a meet.new "Add people" invite sent a bot within about a minute. Meet's invite email has no Reply-To, so the watcher reads the inviter from the subject and the From display name, and acts only when both name the same address (PR #12) |
| `scripts/connect_calendar.py` | One-time, after the bootstrap: registers recorder@'s calendar with Attendee and stores the calendar id |
| `scripts/google_setup.py` | One-time, after the bootstrap: creates the YouTube playlist and the Drive folder and stores their ids |
| `scripts/release.sh <commit>` | From a laptop: puts that commit and the settings on the server and starts them. Outside meeting hours, because a restart ends a running recording |
| `scripts/deploy.sh` | The part of it that runs on the server |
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

## AWS: storage and models

Everything runs on the EC2 instance role. There is no AWS key in any `.env` file. The containers get the role's credentials from the instance metadata service, which is one network hop further away for a container, so set the instance's `HttpPutResponseHopLimit` to 2.

### The recordings bucket

`prd-hiredue-meeting-recordings` in `ap-south-1` is private. Attendee writes `bot_<id>-rec_<id>.mp4` and `debug_screenshot_shot_*.png` at the top level. The glue writes `thumbs/`, `canary/` and `uploaded/`.

Upload video sends the file from the browser straight to the bucket, so the bucket needs this CORS rule:

```json
[{"AllowedOrigins": ["https://meetings.hiredue.com"], "AllowedMethods": ["PUT"], "AllowedHeaders": ["content-type"], "ExposeHeaders": ["ETag"], "MaxAgeSeconds": 3600}]
```

An upload is one S3 multipart upload. The browser asks `/data/uploads/<id>/parts` for 16 links at a time. Each link may write one 8 MB part of `uploaded/<recording id><ext>`. `/data/uploads/<id>/complete` checks that the parts add up to the size the browser declared and joins them. Joining ends the upload id that every link carries, so no link can change the file afterwards. S3 joins the parts in place, so its 5 GB limit on copying a file does not come up.

The glue drops unfinished uploads after 24 hours. Their parts cost money but do not show in a bucket listing, so add a lifecycle rule that aborts incomplete multipart uploads after 2 days in case the glue is down.

### How long links last

A link signed with role credentials dies when those credentials do, whatever lifetime it was given. Credentials last about six hours. `blob.py` builds a new S3 client every 15 minutes so that links start with the newest ones.

| Link | Asked for | When it ends early |
|---|---|---|
| Playback | 4 hours | The player loads `/r/<id>/stream` again, gets a new link and carries on from the same second |
| Download | 15 minutes | A download that has started keeps going. One that was paused has to start again |
| One upload part | 1 hour | The page asks for a new link and sends the part again |

An upload can outlast the sign-in session, which ends about an hour after the admin token was issued. `POST /data/uploads` therefore returns a token that works for that one upload for 24 hours, sent back as `X-Upload-Token`.

### Models on Amazon Bedrock

| Job | Setting | Model |
|---|---|---|
| Notes | `NOTES_MODEL`: the ARN of an application inference profile | DeepSeek V3.2, `deepseek.v3.2` |
| Speech to text | `TRANSCRIPTION_MODEL` in `.env.glue`, and the same value as `OPENAI_MODEL_NAME` in `.env.attendee` | Voxtral Small, `mistral.voxtral-small-24b-2507` |

Attendee cuts a call into one clip per speaker's turn and sends each to an OpenAI-style address. The `transcriber` container answers there and asks Voxtral. Uploaded files go through the same code, `speech.py`, in 2-minute pieces.

```mermaid
flowchart LR
    W[attendee-worker] -- "one speaker's turn, MP3" --> T[transcriber]
    G["recorder-glue (uploads)"] -- "2-minute piece, MP3" --> S[speech.py]
    T --> S
    S -- Converse --> V[Voxtral Small on Bedrock]
    G -- "transcript, Converse" --> D[DeepSeek V3.2 on Bedrock]
```

Voxtral is a chat model that listens. It sometimes invents or repeats sentences, or stops early. ffmpeg measures the sound first, so silence is never sent. When an answer stops while people are still talking, or cannot be believed, the code asks again in pieces of about 40 seconds. If that fails too, that part of the transcript says `[unclear audio]`. One Hindi piece in an English upload gets a second look, because the model sometimes translates. It can still turn a Hindi conversation into English. The top of `speech.py` lists what we saw.

### Google groups from AWS

`/data/google-groups-reader.json` tells Google to accept the instance role in place of a key. It holds no secret. Set it up once, with `ROLE` as the instance role's name:

```bash
PROJECT=hiredue-admin-auth
SA=admin-groups-reader@$PROJECT.iam.gserviceaccount.com
NUM=$(gcloud projects describe $PROJECT --format='value(projectNumber)')
gcloud services enable iam.googleapis.com sts.googleapis.com iamcredentials.googleapis.com --project=$PROJECT
gcloud iam workload-identity-pools create aws-recorder --project=$PROJECT --location=global --display-name="Meeting recorder on AWS"
gcloud iam workload-identity-pools providers create-aws ec2 --project=$PROJECT --location=global --workload-identity-pool=aws-recorder --account-id=079059455419 \
  --attribute-mapping="google.subject=assertion.arn,attribute.aws_role=assertion.arn.extract('assumed-role/{role}/')" \
  --attribute-condition="assertion.arn.startsWith('arn:aws:sts::079059455419:assumed-role/$ROLE/')"
gcloud iam service-accounts add-iam-policy-binding $SA --project=$PROJECT --role=roles/iam.workloadIdentityUser \
  --member="principalSet://iam.googleapis.com/projects/$NUM/locations/global/workloadIdentityPools/aws-recorder/attribute.aws_role/$ROLE"
gcloud iam workload-identity-pools create-cred-config projects/$NUM/locations/global/workloadIdentityPools/aws-recorder/providers/ec2 \
  --service-account=$SA --aws --enable-imdsv2 --output-file=google-groups-reader.json
```

Then copy the file into the glue's `/data` volume, readable by uid 10001. If creating the provider is refused, the organisation policy `iam.workloadIdentityPoolAwsAccounts` has to allow account 079059455419 first.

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

The watch page's Access dialog has "Share with a group". The list comes live from the Admin SDK Directory API (`GET /data/groups`, cached ten minutes), read as the service account `admin-groups-reader@hiredue-admin-auth`, which holds the Workspace "Groups Reader" admin role. The instance reaches it through Workload Identity Federation with its EC2 role, because the organisation blocks service-account keys. A refresh never holds up a page: the cached list is served while a background thread fetches a new one, and only the first load after a restart waits, for up to 3 seconds. A group grant is stored in `recording_access` as `group:<group email>`, and a person can open the recording when that group is in their `cognito:groups` at sign-in. If the credential file is missing or Google refuses, the picker says so and the rest of the dialog works.

### Settings

| Variable | Production value |
|---|---|
| `ADMIN_URL` | `https://admin.hiredue.com` (default) |
| `ADMIN_COGNITO_REGION` | `ap-south-1` (default) |
| `ADMIN_COGNITO_POOL_ID` | `ap-south-1_LRq66WSxj` (default) |
| `ADMIN_COGNITO_CLIENT_ID` | The admin web app's client id in that pool. Empty refuses every sign-in |
| `SESSION_SECRET` | A long random string (`openssl rand -hex 32`), from `.secrets/secrets.json` → `meeting_recorder.session_secret`. Empty refuses every sign-in; changing it signs everyone out |
| `GOOGLE_GROUPS_SA_KEY_FILE` | `/data/google-groups-reader.json`, the Workload Identity Federation config for the EC2 instance role (not a key), copied into the glue's volume |
| `EMBED_ORIGINS` | `https://admin.hiredue.com` (default) |

`ACCESS_AUD` and `ACCESS_TEAM_DOMAIN` are gone.
