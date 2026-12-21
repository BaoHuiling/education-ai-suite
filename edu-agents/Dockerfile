# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
#
# edu-agents service image: the backend and the reference UI it serves at /.
# Built and started by compose.yaml in this folder (README, "Linux: Docker").

# ---- reference UI ----
FROM node:22-bookworm-slim AS ui-builder
ARG HTTP_PROXY=""
ARG HTTPS_PROXY=""
ARG NO_PROXY=""
WORKDIR /ui
COPY ui/package.json ui/package-lock.json ./
# The page is served by the backend; the Electron window is not in the image, so skip its download.
RUN ELECTRON_SKIP_BINARY_DOWNLOAD=1 HTTP_PROXY="$HTTP_PROXY" HTTPS_PROXY="$HTTPS_PROXY" NO_PROXY="$NO_PROXY" \
    npm ci --no-audit --no-fund
COPY ui/ ./
RUN npm run build

# ---- backend ----
FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1
ARG HTTP_PROXY=""
ARG HTTPS_PROXY=""
ARG NO_PROXY=""
WORKDIR /app
COPY requirements.txt ./
RUN HTTP_PROXY="$HTTP_PROXY" HTTPS_PROXY="$HTTPS_PROXY" NO_PROXY="$NO_PROXY" \
    pip install --no-cache-dir -r requirements.txt

# /data is the named volume of compose.yaml; created here so the volume belongs to the app user.
RUN useradd --create-home --uid 10001 app && mkdir -p /data && chown app:app /data

# Run from the folder, not an installed package: packs/, types/, profiles/ and ui/dist are found
# next to the edu_agents package.
COPY edu_agents/ ./edu_agents/
COPY packs/ ./packs/
COPY types/ ./types/
COPY profiles/ ./profiles/
COPY config/ ./config/
COPY --from=ui-builder /ui/dist ./ui/dist

USER app
EXPOSE 8100
HEALTHCHECK --interval=15s --timeout=5s --start-period=30s --retries=5 \
    CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8100/api/v1/health').status==200 else 1)"
CMD ["python", "-m", "edu_agents", "--config", "config/docker.yaml"]
