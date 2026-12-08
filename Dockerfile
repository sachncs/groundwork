# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
#
# One image, two uses: the MCP server (the default "serve" arguments)
# and the Cloud Run job, whose arguments select watch, evaluate or
# extract. The bundle is baked in at the commit the gate admitted.
#
#   docker build --platform=linux/amd64 --build-arg=BUNDLE=bundle \
#     --build-arg=COMMIT=<sha> .

FROM python:3.12-slim

# Git, so a watch job can commit its edits and push them on a branch.
RUN apt-get update \
    && apt-get install --yes --no-install-recommends git \
    && rm -rf /var/lib/apt/lists/*

COPY --from=ghcr.io/astral-sh/uv:0.13.9 /uv /uvx /bin/

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    PYTHONUNBUFFERED=1 \
    PATH="/app/.venv/bin:${PATH}"

WORKDIR /app

# Dependencies first, so a code change reuses the cached layer.
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --no-install-project

COPY . .
RUN uv sync --frozen --no-dev

# The runtime user. It owns the working directory, so evaluate can
# write runs/ there, and the bundle, so watch can edit it. A bundle
# the copy above brought in is removed, so the one below is the only
# copy and the user owns all of it.
RUN useradd --system --uid 10001 --user-group --no-create-home groundwork \
    && rm -rf /app/bundle \
    && mkdir --parents /app/runs \
    && chown groundwork:groundwork /app /app/runs

# The bundle folder, checked out at the pinned commit before the
# build. A watch job pushes its edits, so the folder should be a Git
# clone of the bundle's repository.
ARG BUNDLE=bundle
ARG COMMIT=unknown
COPY --chown=groundwork:groundwork ${BUNDLE} /app/bundle
LABEL org.opencontainers.image.revision="${COMMIT}"
ENV GROUNDWORK_COMMIT="${COMMIT}"

USER groundwork

ENTRYPOINT ["groundwork"]
CMD ["serve"]
