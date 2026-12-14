# syntax=docker/dockerfile:1
#
# Multi-stage Docker image that compiles Zephyr RTOS firmwares with GCC
# `-fcallgraph-info=su,da` and stores their build artifacts under /opt/firmwares/
# for automated szuncover stack analysis reports in CI.
#
# To add a new firmware <name>:
#   1. Add docker/firmwares/<name>/{build.sh,szuncover.json,report_targets.env}
#   2. Add a `FROM zephyr-base AS <name>-builder` stage below
#   3. Add `COPY --from=<name>-builder /opt/firmwares/<name> /opt/firmwares/<name>` in the final stage

ARG ZEPHYR_CI_IMAGE=ghcr.io/zephyrproject-rtos/ci:latest

FROM ${ZEPHYR_CI_IMAGE} AS zephyr-base
USER root
ENV DEBIAN_FRONTEND=noninteractive
ENV PIP_BREAK_SYSTEM_PACKAGES=1

# `ghcr.io/zephyrproject-rtos/ci:latest` ships Zephyr SDK 1.x for upstream Zephyr `main`,
# while projects pinned to Zephyr 3.x / 4.0 (such as ZSWatch / NCS) require Zephyr SDK 0.16.x
# (CMake enforces same-major-version matching between 0.x and 1.x).
# Pre-cache minimal SDK 0.16.8 (arm-zephyr-eabi + host tools) alongside 1.x and provide
# `ensure_zephyr_sdk.sh` so each firmware stage automatically selects (or downloads) its matching SDK.
RUN apt-get update && \
    apt-get install -y --no-install-recommends curl && \
    rm -rf /var/lib/apt/lists/*
COPY ensure_zephyr_sdk.sh /usr/local/bin/ensure_zephyr_sdk.sh
RUN chmod +x /usr/local/bin/ensure_zephyr_sdk.sh && \
    /usr/local/bin/ensure_zephyr_sdk.sh --preinstall 0.16.8 arm-zephyr-eabi

# ---------------------------------------------------------------------------
# Stage 1: CANnectivity USB-to-CAN / CAN-FD firmware builds
# ---------------------------------------------------------------------------
FROM zephyr-base AS cannectivity-builder
ARG CANNECTIVITY_REF=main
ARG CACHE_DATE=cached
COPY firmwares/cannectivity /tmp/fw-spec
RUN echo "Cache token: ${CACHE_DATE}" && \
    chmod +x /tmp/fw-spec/build.sh && \
    CANNECTIVITY_REF="${CANNECTIVITY_REF}" /tmp/fw-spec/build.sh /opt/firmwares/cannectivity && \
    cp /tmp/fw-spec/szuncover.json /tmp/fw-spec/report_targets.env /opt/firmwares/cannectivity/

# ---------------------------------------------------------------------------
# Stage 2: ZSWatch smartwatch firmware builds
# ---------------------------------------------------------------------------
# FROM zephyr-base AS zswatch-builder
# ARG ZSWATCH_REF=main
# ARG CACHE_DATE=cached
# COPY firmwares/zswatch /tmp/fw-spec
# RUN echo "Cache token: ${CACHE_DATE}" && \
#     chmod +x /tmp/fw-spec/build.sh && \
#     ZSWATCH_REF="${ZSWATCH_REF}" /tmp/fw-spec/build.sh /opt/firmwares/zswatch && \
#     cp /tmp/fw-spec/szuncover.json /tmp/fw-spec/report_targets.env /opt/firmwares/zswatch/

# ---------------------------------------------------------------------------
# Final runtime image: lightweight Python + all compiled firmware build trees
# ---------------------------------------------------------------------------
FROM python:3.12-slim AS runtime

RUN apt-get update && \
    apt-get install -y --no-install-recommends bash findutils git && \
    rm -rf /var/lib/apt/lists/* && \
    pip install --no-cache-dir "uv_build>=0.12.19,<0.13.0"

COPY --from=cannectivity-builder /opt/firmwares/cannectivity /opt/firmwares/cannectivity
# COPY --from=zswatch-builder /opt/firmwares/zswatch /opt/firmwares/zswatch
COPY run_reports.sh /usr/local/bin/run_reports.sh
RUN chmod +x /usr/local/bin/run_reports.sh

WORKDIR /workspace
