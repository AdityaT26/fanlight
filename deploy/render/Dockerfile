# Fanlight on Render's free plan (see render.yaml at the repo root).
#
# The free plan sleeps after 15 minutes without traffic, wipes the disk when it
# does and gives the server a tenth of a CPU, so this image:
#   - keeps readers, events and stories in MongoDB (FANLIGHT_STORE_URI), not SQLite;
#   - opens the port at once and loads the news behind it (FANLIGHT_BACKGROUND_START),
#     so the first visit after a sleep sees "waking up" instead of a dead page;
#   - keeps the image cache small to stay well inside 512 MB.
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /app

COPY pyproject.toml README.md ./
COPY fanlight ./fanlight
# pip compiles bytecode at install time, so a waking server spends its small CPU
# share on the news instead of compiling. Only then is writing bytecode turned off.
RUN pip install ".[mongo]"

ENV PYTHONDONTWRITEBYTECODE=1 FANLIGHT_STATE_DIR=/tmp/fanlight FANLIGHT_PUBLIC=1 \
    FANLIGHT_BACKGROUND_START=1 FANLIGHT_IMAGE_CACHE_MB=32 PORT=10000

RUN useradd --create-home app
USER app
EXPOSE 10000
CMD ["sh", "-c", "exec fanlight serve --host 0.0.0.0 --port \"${PORT}\" --source live --public"]
