#!/usr/bin/env bash
# Renders .env.attendee, .env.glue, .env.telemetry and .pg_password from .secrets/secrets.json. Run from the hiredue-dev directory, or let scripts/release.sh do it. Never commit the outputs.
set -euo pipefail
S=${SECRETS:-.secrets/secrets.json}
OUT=${OUT:-hiredue-meeting-recorder}
g() { jq -r ".meeting_recorder.$1 // \"\"" "$S"; }
NOTES_MODEL=$(g notes_model)
SPEECH_MODEL=$(g speech_model)
SPEECH_MODEL=${SPEECH_MODEL:-mistral.voxtral-small-24b-2507}
sed -e "s|^DJANGO_SECRET_KEY=.*|DJANGO_SECRET_KEY=$(g django_secret_key)|" \
    -e "s|^CREDENTIALS_ENCRYPTION_KEY=.*|CREDENTIALS_ENCRYPTION_KEY=$(g credentials_encryption_key)|" \
    -e "s|^POSTGRES_PASSWORD=.*|POSTGRES_PASSWORD=$(g postgres_password)|" \
    -e "s|^OPENAI_MODEL_NAME=.*|OPENAI_MODEL_NAME=$SPEECH_MODEL|" \
    "$OUT/.env.attendee.example" > "$OUT/.env.attendee"
sed -e "s|^ATTENDEE_API_KEY=.*|ATTENDEE_API_KEY=$(g attendee_api_key)|" \
    -e "s|^ATTENDEE_WEBHOOK_SECRET=.*|ATTENDEE_WEBHOOK_SECRET=$(g attendee_webhook_secret)|" \
    -e "s|^ATTENDEE_CALENDAR_ID=.*|ATTENDEE_CALENDAR_ID=$(g attendee_calendar_id)|" \
    -e "s|^GOOGLE_CLIENT_ID=.*|GOOGLE_CLIENT_ID=$(g google_oauth_client_id)|" \
    -e "s|^GOOGLE_CLIENT_SECRET=.*|GOOGLE_CLIENT_SECRET=$(g google_oauth_client_secret)|" \
    -e "s|^GOOGLE_REFRESH_TOKEN=.*|GOOGLE_REFRESH_TOKEN=$(g google_refresh_token)|" \
    -e "s|^GOOGLE_YOUTUBE_REFRESH_TOKEN=.*|GOOGLE_YOUTUBE_REFRESH_TOKEN=$(g google_youtube_refresh_token)|" \
    -e "s|^YOUTUBE_PLAYLIST_ID=.*|YOUTUBE_PLAYLIST_ID=$(g youtube_playlist_id)|" \
    -e "s|^DRIVE_ROOT_FOLDER_ID=.*|DRIVE_ROOT_FOLDER_ID=$(g drive_root_folder_id)|" \
    -e "s|^NOTES_MODEL=.*|NOTES_MODEL=${NOTES_MODEL:-deepseek.v3.2}|" \
    -e "s|^TRANSCRIPTION_MODEL=.*|TRANSCRIPTION_MODEL=$SPEECH_MODEL|" \
    -e "s|^DOC_TEMPLATE_ID=.*|DOC_TEMPLATE_ID=$(g doc_template_id)|" \
    -e "s|^ADMIN_COGNITO_CLIENT_ID=.*|ADMIN_COGNITO_CLIENT_ID=$(g admin_cognito_client_id)|" \
    -e "s|^SESSION_SECRET=.*|SESSION_SECRET=$(g session_secret)|" \
    -e "s|^ATTENDEE_COMMIT=.*|ATTENDEE_COMMIT=$(tr -d '[:space:]' < "$OUT/ATTENDEE_COMMIT")|" \
    "$OUT/.env.glue.example" > "$OUT/.env.glue"
sed -e "s|^COGNITO_PASSWORD=.*|COGNITO_PASSWORD=$(jq -r '.cognito.backend_telemetry_password // empty' "$S")|" "$OUT/.env.telemetry.example" > "$OUT/.env.telemetry"
g postgres_password > "$OUT/.pg_password"
chmod 600 "$OUT/.env.attendee" "$OUT/.env.glue" "$OUT/.env.telemetry" "$OUT/.pg_password"
echo "rendered $OUT/.env.attendee $OUT/.env.glue $OUT/.env.telemetry $OUT/.pg_password"
