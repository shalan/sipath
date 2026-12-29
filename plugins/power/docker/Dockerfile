# SPDX-License-Identifier: Apache-2.0
# Parent is the qualified multi-platform manifest in sipath/toolchain.json.
FROM rust:1.91.1@sha256:8514999d4786ef12efe89239e86b3d0a021b94b9d35108c8efe6c79ca7dc1a65 AS build
ARG TRACE2POWER_REV=f5d18d47c6274ff1bde401cbf73a74b091bd35ea
WORKDIR /build
ADD --checksum=sha256:323d5075dc6f02ab67a176d07cf5c95114c7648b50dd39b64168249458498000 https://codeload.github.com/antmicro/trace2power/tar.gz/${TRACE2POWER_REV} /tmp/source.tar.gz
RUN tar -xzf /tmp/source.tar.gz --strip-components=1 \
 && cargo build --release --locked --bin trace2power \
 && printf 'trace2power %s (%s)\n' "$(sed -n 's/^version = "\(.*\)"/\1/p' Cargo.toml | head -1)" "${TRACE2POWER_REV}" > version

FROM ghcr.io/shalan/sipath-tools@sha256:81cd37026ba19001c208b94fdd30f77e9ce0bfb8a06587b245f653af3b12a8d6
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends g++ make \
 && rm -rf /var/lib/apt/lists/*
COPY --from=build /build/target/release/trace2power /usr/local/bin/
COPY --from=build /build/version /usr/local/share/trace2power.version
COPY --from=build /build/LICENSE /usr/local/share/doc/trace2power/LICENSE
RUN trace2power --help >/dev/null && verilator --version && g++ --version && openroad -version
