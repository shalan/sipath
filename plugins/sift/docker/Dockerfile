# syntax=docker/dockerfile:1.7
# sipath-sift-tools: sipath's locked tools image plus the tools SiFT adds (Quaigh).
# Everything sipath runs stays exactly as locked; only /usr/local/bin/quaigh is new.
#   docker build -t sipath-sift-tools:0.1.0 docker
ARG BASE=ghcr.io/shalan/sipath-tools@sha256:0cf1d7fec8a18fe453967ca0c1a2bcfc2110e750b58cfaf30fc346abe97bae4c
ARG RUST=rust:1.91-slim-bookworm
ARG QUAIGH_VERSION=0.0.6

FROM ${RUST} AS quaigh
ARG QUAIGH_VERSION
# openssl-sys (a dependency of Quaigh's crates) builds against the system OpenSSL
RUN apt-get update && apt-get install -y --no-install-recommends pkg-config libssl-dev \
 && rm -rf /var/lib/apt/lists/*
RUN cargo install quaigh --version "${QUAIGH_VERSION}" --root /opt/quaigh \
 && /opt/quaigh/bin/quaigh --version

FROM ${BASE}
COPY --from=quaigh /opt/quaigh/bin/quaigh /usr/local/bin/quaigh
RUN quaigh --version
LABEL org.opencontainers.image.title="sipath-sift-tools" \
      org.opencontainers.image.description="sipath tools image plus Quaigh for SiFT" \
      org.opencontainers.image.licenses="Apache-2.0"
