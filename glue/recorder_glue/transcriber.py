"""POST /v1/audio/transcriptions in OpenAI's shape, answered by Voxtral on Bedrock. Attendee transcribes each speaker's turn by calling whatever OPENAI_BASE_URL names, and it cannot call Bedrock itself.

It runs as its own container (docker-compose.yml, `transcriber`) so a restart of the website never interrupts a live transcript. It has no sign-in: only containers on the Compose network can reach it, and Caddy does not route to it.
"""
from __future__ import annotations

import logging
import os
import subprocess
import tempfile
from typing import Any

from botocore.exceptions import BotoCoreError, ClientError
from fastapi import FastAPI, File, Form, HTTPException, UploadFile

from . import bedrock, speech
from .config import Settings
from .thumbs import _run
from .uploads import chunk_duration_command, extract_command

logging.basicConfig(level=logging.INFO)
log = logging.getLogger(__name__)
settings = Settings.from_env()
app = FastAPI(title="recorder-transcriber")


def client() -> Any:
    return bedrock.client(settings.aws_region)


def _seconds(path: str) -> float:
    return float(_run(subprocess.run, chunk_duration_command(path)).strip())


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/v1/audio/transcriptions")
def transcribe(file: UploadFile = File(...), prompt: str = Form("")) -> dict[str, str]:
    """{text}. The model asked for is ignored: TRANSCRIPTION_MODEL decides. A 502 makes Attendee try the turn again, up to five times."""
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "turn.mp3")
        with open(path, "wb") as f:
            f.write(file.file.read())
        try:
            seconds = _seconds(path)
            clips = [(path, seconds)]
            if seconds > speech.MAX_CLIP_S:  # Attendee lets one person's turn run to five minutes
                _run(subprocess.run, extract_command(path, tmp))
                clips = [(p, _seconds(p)) for p in sorted(os.path.join(tmp, n) for n in os.listdir(tmp) if n.startswith("chunk_"))]
            texts = [speech.words(speech.transcribe(client(), settings.transcription_model, p, d, prompt, run=subprocess.run)) for p, d in clips]
        except (ClientError, BotoCoreError, RuntimeError) as e:
            log.warning("transcription failed: %s", e)
            raise HTTPException(status_code=502, detail=str(e)[:300]) from e
    return {"text": " ".join(t for t in texts if t)}
