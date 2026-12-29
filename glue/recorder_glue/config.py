"""Settings come from the environment, rendered by scripts/render-env.sh. Nothing here is a secret source itself."""
from __future__ import annotations

import os
from dataclasses import dataclass


# The founders: they see every recording. ADMIN_EMAILS overrides it.
FOUNDERS = ("shivam.kasera@hiredue.com", "rishabh.bagaria@hiredue.com", "sanglap.kundu@hiredue.com")


@dataclass(frozen=True)
class Settings:
    attendee_base_url: str
    attendee_api_key: str
    attendee_webhook_secret: str
    attendee_calendar_id: str
    recorder_email: str
    bot_name: str
    no_rec_tag: str
    transcription_model: str  # Bedrock model id or application inference profile ARN
    google_client_id: str
    google_client_secret: str
    google_refresh_token: str
    youtube_playlist_id: str
    drive_root_folder_id: str
    notes_model: str  # Bedrock model id or application inference profile ARN
    email_from: str
    db_path: str
    work_dir: str
    google_youtube_refresh_token: str = ""
    keep_mp4_days: int = 3
    email_domain: str = "hiredue.com"
    founders_group: str = "founders@hiredue.com"
    youtube_privacy: str = "unlisted"
    doc_template_id: str = ""
    gmail_invite_watch: bool = True
    initial_wait_seconds: int = 1200
    alone_grace_seconds: int = 300
    docker_socket: str = "/var/run/docker.sock"
    admin_emails: tuple[str, ...] = FOUNDERS
    public_base_url: str = "https://meetings.hiredue.com"
    recording_bucket: str = ""  # the S3 bucket Attendee writes to; read with the instance role, so there is no key
    aws_region: str = "ap-south-1"
    canary_enabled: bool = True
    canary_at: str = "07:00"  # India time, HH:MM
    attendee_commit: str = ""  # the pinned Attendee commit, quoted in the daily check's failure email when set
    embed_origins: tuple[str, ...] = ("https://admin.hiredue.com",)  # sites allowed to show these pages in a frame (the admin panel's Meeting recorder section)
    admin_url: str = "https://admin.hiredue.com"  # the one place people sign in; these pages live at admin_url + /meeting-recorder
    admin_cognito_region: str = "ap-south-1"
    admin_cognito_pool_id: str = "ap-south-1_LRq66WSxj"  # the admin panel's user pool, which signs people in with Google
    admin_cognito_client_id: str = ""  # the admin web app's client id, the audience of its ID tokens; empty refuses every sign-in
    session_secret: str = ""  # signs the session cookie; empty refuses every sign-in
    google_groups_sa_key_file: str = ""  # Google credential file (in production a Workload Identity Federation config for the EC2 instance role, not a key) for the service account with the Workspace Groups Reader role, behind the Access dialog's group picker

    @classmethod
    def from_env(cls) -> "Settings":
        e = os.environ.get
        return cls(
            attendee_base_url=e("ATTENDEE_BASE_URL", "http://attendee-app:8000").rstrip("/"),
            attendee_api_key=e("ATTENDEE_API_KEY", ""),
            attendee_webhook_secret=e("ATTENDEE_WEBHOOK_SECRET", ""),
            attendee_calendar_id=e("ATTENDEE_CALENDAR_ID", ""),
            recorder_email=e("RECORDER_EMAIL", "recorder@hiredue.com").lower(),
            bot_name=e("BOT_NAME", "HireDue Recorder"),
            no_rec_tag=e("NO_REC_TAG", "[no-rec]"),
            transcription_model=e("TRANSCRIPTION_MODEL", "mistral.voxtral-small-24b-2507"),
            google_client_id=e("GOOGLE_CLIENT_ID", ""),
            google_client_secret=e("GOOGLE_CLIENT_SECRET", ""),
            google_refresh_token=e("GOOGLE_REFRESH_TOKEN", ""),
            youtube_playlist_id=e("YOUTUBE_PLAYLIST_ID", ""),
            drive_root_folder_id=e("DRIVE_ROOT_FOLDER_ID", ""),
            notes_model=e("NOTES_MODEL", "deepseek.v3.2"),
            email_from=e("EMAIL_FROM", "recorder@hiredue.com"),
            db_path=e("DB_PATH", "/data/glue.sqlite3"),
            work_dir=e("WORK_DIR", "/data/work"),
            google_youtube_refresh_token=e("GOOGLE_YOUTUBE_REFRESH_TOKEN", ""),
            keep_mp4_days=int(e("KEEP_MP4_DAYS", "3")),
            email_domain=e("EMAIL_DOMAIN", "hiredue.com").lower(),
            founders_group=e("FOUNDERS_GROUP", "founders@hiredue.com").lower(),
            youtube_privacy=e("YOUTUBE_PRIVACY", "unlisted"),
            doc_template_id=e("DOC_TEMPLATE_ID", ""),
            gmail_invite_watch=e("GMAIL_INVITE_WATCH", "true").lower() == "true",
            initial_wait_seconds=int(e("INITIAL_WAIT_SECONDS", "1200")),
            alone_grace_seconds=int(e("ALONE_GRACE_SECONDS", "300")),
            docker_socket=e("DOCKER_SOCKET", "/var/run/docker.sock"),
            admin_emails=tuple(x.strip().lower() for x in e("ADMIN_EMAILS", ",".join(FOUNDERS)).split(",") if x.strip()),
            public_base_url=e("PUBLIC_BASE_URL", "https://meetings.hiredue.com").rstrip("/"),
            recording_bucket=e("RECORDING_BUCKET", ""),
            aws_region=e("AWS_REGION", "ap-south-1"),
            canary_enabled=e("CANARY_ENABLED", "true").lower() == "true",
            canary_at=e("CANARY_AT", "07:00"),
            attendee_commit=e("ATTENDEE_COMMIT", ""),
            embed_origins=tuple(x.strip().rstrip("/") for x in e("EMBED_ORIGINS", "https://admin.hiredue.com").split(",") if x.strip()),
            admin_url=e("ADMIN_URL", "https://admin.hiredue.com").rstrip("/"),
            admin_cognito_region=e("ADMIN_COGNITO_REGION", "ap-south-1"),
            admin_cognito_pool_id=e("ADMIN_COGNITO_POOL_ID", "ap-south-1_LRq66WSxj"),
            admin_cognito_client_id=e("ADMIN_COGNITO_CLIENT_ID", ""),
            session_secret=e("SESSION_SECRET", ""),
            google_groups_sa_key_file=e("GOOGLE_GROUPS_SA_KEY_FILE", ""),
        )
