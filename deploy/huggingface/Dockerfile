# Hugging Face Space for Fanlight: builds the latest main branch from GitHub and
# serves live news on the port Spaces expect. Readers and fetched stories live
# in /tmp, so a restart starts clean (fine for a demo).
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 \
    FANLIGHT_STATE_DIR=/tmp/fanlight FANLIGHT_PUBLIC=1

# Changes whenever main gets a new commit, so a rebuild never reuses a stale install.
ADD https://api.github.com/repos/AdityaT26/fanlight/commits/main /tmp/fanlight-commit.json
RUN pip install "https://github.com/AdityaT26/fanlight/archive/refs/heads/main.zip"

RUN useradd --create-home --uid 1000 app
USER app
EXPOSE 7860
CMD ["fanlight", "serve", "--host", "0.0.0.0", "--port", "7860", "--source", "live", "--public"]
