# Copyright 2026 The Groundwork Authors. All rights reserved.
#
# One image, two uses: the MCP server (the default "serve" arguments)
# and the Cloud Run job, whose arguments select watch, evaluate or
# extract. The bundle is baked in at the commit the gate admitted.
#
#   docker build --build-arg=BUNDLE=bundle --build-arg=COMMIT=<sha> .

FROM python:3.12-slim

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

# The bundle folder, checked out at the pinned commit before the
# build.
ARG BUNDLE=bundle
ARG COMMIT=unknown
COPY ${BUNDLE} /app/bundle
LABEL org.opencontainers.image.revision="${COMMIT}"
ENV GROUNDWORK_COMMIT="${COMMIT}"

RUN useradd --system --uid 10001 --no-create-home groundwork
USER groundwork

ENTRYPOINT ["groundwork"]
CMD ["serve"]
