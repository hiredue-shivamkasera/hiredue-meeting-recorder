FROM python:3.12-slim
# ffmpeg makes the thumbnails and filmstrips (recorder_glue/thumbs.py).
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg && rm -rf /var/lib/apt/lists/*
RUN useradd --create-home --uid 10001 glue
WORKDIR /app
COPY pyproject.toml ./
COPY recorder_glue ./recorder_glue
RUN pip install --no-cache-dir . && mkdir -p /data && chown glue:glue /data
USER glue
EXPOSE 8080
CMD ["uvicorn", "recorder_glue.app:app", "--host", "0.0.0.0", "--port", "8080"]
