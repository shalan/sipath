FROM debian:12-slim@sha256:e67eeead736ff7bbe258ef088bff683635c561b1fcfefad0806c1df4ab49ce0e
RUN apt-get update && apt-get install -y --no-install-recommends gcc-multilib g++-multilib ca-certificates squashfs-tools \
    && rm -rf /var/lib/apt/lists/*
ARG BAMBU_ARCHIVE=https://release.bambuhls.eu/bambu-2026.11.AppImage
ADD ${BAMBU_ARCHIVE} /tmp/bambu.AppImage
# The pinned type-2 AppImage's ELF ends at byte 193728. Extract it without FUSE or executing the image.
RUN echo '6e8cd7049c09ef48ec7ea2ece88e91f2c70bf67547c77a71b6ff44c4e008fa06  /tmp/bambu.AppImage' | sha256sum -c - \
    && unsquashfs -no-progress -offset 193728 -dest /opt/panda /tmp/bambu.AppImage > /dev/null \
    && rm /tmp/bambu.AppImage
# AppRun changes the working directory to the distribution's usr directory.
# Invoke the same compiler in the caller's directory so its RTL survives the container.
RUN printf '%s\n' '#!/bin/bash' 'source /opt/panda/usr/settings.sh' 'exec /opt/panda/usr/bin/bambu "$@"' > /usr/local/bin/bambu \
    && chmod +x /usr/local/bin/bambu
