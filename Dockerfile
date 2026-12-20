# Single image for every command in docs/submission_checklist.md.
#
# python:3.12-slim is an official multi-architecture image, and every
# dependency in requirements.txt publishes manylinux wheels for both
# linux/amd64 and linux/arm64 at this Python version. That matters because the
# evaluation runs on Apple Silicon: without wheels, pip would fall back to
# compiling numpy and scipy from source inside the container, which needs a
# toolchain this image does not carry and would take many minutes if it worked
# at all.
#
# Python is pinned to 3.12 rather than tracking the newest release precisely to
# keep that wheel guarantee. The code itself needs 3.11 or newer for tomllib.
FROM python:3.12-slim

# PYTHONUNBUFFERED keeps the structured console log in order when stdout is a
# pipe, which is how `docker compose run` captures it.
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# Dependencies first, so editing source does not invalidate the pip layer.
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

# Written to by the pipeline; created here so a bind mount is not required for
# the image to work standalone.
RUN mkdir -p outputs logs outputs/sql

# The container runs as root deliberately. Bind-mounted output directories are
# owned by the host user, and a fixed non-root UID in the image collides with
# that differently on Docker Desktop, OrbStack, Colima and rootless Podman --
# all four of which docs/submission_checklist.md says may be used. A failed
# write to outputs/ would break the evaluation, and the security benefit of a
# non-root user in a local analysis container with no network service is small.
# See DECISIONS.md A12.

CMD ["python", "-m", "pipeline.run"]
