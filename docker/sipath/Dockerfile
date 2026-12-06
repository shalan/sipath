# syntax=docker/dockerfile:1.7
# The SiPath tools image: every tool a SiPath run calls, built from pinned sources
# for linux/amd64 and linux/arm64 alike, so both architectures carry the same
# versions. `sipath qualify` judges an image before it is locked in
# sipath/toolchain.json (images.sipath).
#
#   docker buildx build --platform linux/arm64 -t sipath/tools:dev docker/sipath
#
# Layout follows the OpenROAD-flow-scripts image, which SiPath's runner expects:
#   /OpenROAD-flow-scripts/tools/install/{OpenROAD,yosys}   OpenROAD, Yosys (with slang)
#   /OpenROAD-flow-scripts/flow/platforms                   ORFS platform files (sky130hd, ihp-sg13g2)
#   /usr/bin/klayout                                        KLayout (Ruby and Python, Qt 6)
#   /usr/local/bin/{magic,netgen,cvc_rv,cf-precheck}       Magic, Netgen, CVC, ChipFoundry's precheck
#   iverilog, verilator                                     RTL simulation and lint (Ubuntu packages)
ARG BASE=ubuntu:26.04

# --- OpenROAD's dependencies, by ORFS's own installer at the pinned commit -----------------------
FROM ${BASE} AS deps
ARG ORFS_REPO=https://github.com/The-OpenROAD-Project/OpenROAD-flow-scripts.git
# ORFS 26Q4-639-g0a50d3f18: OpenROAD 93e80ffb10 (26Q4-2853), Yosys a5af9d690 (0.68+)
ARG ORFS_COMMIT=0a50d3f18e509052c9fc29a717d82c33e21db406
ENV DEBIAN_FRONTEND=noninteractive TZ=UTC \
    VIRTUAL_ENV=/opt/orfs-python PATH=/opt/orfs-python/bin:$PATH
RUN apt-get update \
 && apt-get install -y --no-install-recommends git ca-certificates sudo wget curl python3 python3-venv \
 && rm -rf /var/lib/apt/lists/*
RUN git clone --filter=blob:none "${ORFS_REPO}" /OpenROAD-flow-scripts \
 && cd /OpenROAD-flow-scripts && git checkout -q "${ORFS_COMMIT}" \
 && git submodule update --init --recursive tools/OpenROAD tools/yosys
RUN python3 -m venv "${VIRTUAL_ENV}" \
 && cd /OpenROAD-flow-scripts && ./etc/DependencyInstaller.sh -base && ./etc/DependencyInstaller.sh -common \
 && rm -rf /var/lib/apt/lists/* /root/.cache
# the X11/xcb libraries OpenROAD's GUI (Qt, built by its Bazel) links against: the installer above does not add
# them on aarch64
RUN apt-get update \
 && apt-get install -y --no-install-recommends libice-dev libsm-dev libx11-xcb-dev libdbus-1-dev libfontconfig-dev \
      libxcb-cursor-dev libxcb-icccm4-dev libxcb-image0-dev libxcb-keysyms1-dev libxcb-randr0-dev libxcb-render0-dev \
      libxcb-render-util0-dev libxcb-shape0-dev libxcb-shm0-dev libxcb-sync-dev libxcb-util-dev libxcb-xfixes0-dev \
      libxcb-xkb-dev libxkbcommon-dev libxkbcommon-x11-dev \
 && rm -rf /var/lib/apt/lists/*

# --- OpenROAD and Yosys, built as ORFS builds them ------------------------------------------------
FROM deps AS orfs
# The same code on both architectures: char is signed (x86's default; aarch64's is unsigned, and the LEF/DEF
# readers compare a char with EOF), and Qt 6.9.1's qsimd.cpp, which calls getenv() on aarch64 without <stdlib.h>,
# gets the header
RUN printf '%s\n' 'build --copt=-fsigned-char --host_copt=-fsigned-char' \
      'build --per_file_copt=.*/qsimd\.cpp@-include,stdlib.h' \
      'build --host_per_file_copt=.*/qsimd\.cpp@-include,stdlib.h' > /OpenROAD-flow-scripts/tools/OpenROAD/user.bazelrc
# On aarch64 Qt links the system X11/xcb/xkbcommon libraries (qt-bazel's link stubs are x86_64 only), which need
# newer glibc symbols than the hermetic toolchain's sysroot carries. They resolve at run time from this image's
# own glibc, so lld's check of shared libraries' undefined symbols is turned off there; `openroad -version` below
# proves the binary loads.
RUN if [ "$(uname -m)" = aarch64 ]; then \
      echo 'build --linkopt=-Wl,--allow-shlib-undefined' >> /OpenROAD-flow-scripts/tools/OpenROAD/user.bazelrc; fi
# Bazel's output base in a cache mount (per architecture): a rebuild after a failure is incremental
ARG TARGETARCH
RUN --mount=type=cache,target=/root/.cache/bazel,id=bazel-${TARGETARCH} cd /OpenROAD-flow-scripts \
 && ./build_openroad.sh --local --no_init --threads "$(nproc)" \
 && tools/install/OpenROAD/bin/openroad -version && tools/install/yosys/bin/yosys -V

# --- KLayout (the program: DRC and LVS decks run in its Ruby engine) -----------------------------
FROM ${BASE} AS klayout
ARG KLAYOUT_TAG=v0.30.13
ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update \
 && apt-get install -y --no-install-recommends git ca-certificates build-essential python3 python3-dev \
      ruby ruby-dev qt6-base-dev qt6-base-dev-tools qt6-tools-dev qt6-tools-dev-tools qt6-svg-dev qt6-5compat-dev libqt6opengl6-dev \
      libgl-dev zlib1g-dev libgit2-dev libcurl4-openssl-dev libexpat1-dev \
 && rm -rf /var/lib/apt/lists/*
RUN git clone --depth 1 --branch "${KLAYOUT_TAG}" https://github.com/KLayout/klayout.git /tmp/klayout \
 && cd /tmp/klayout \
 && ./build.sh -qmake /usr/lib/qt6/bin/qmake -j"$(nproc)" -without-qtbinding -without-qt-multimedia \
      -bin /usr/lib/klayout -rpath /usr/lib/klayout -build /tmp/kl-build \
 && /usr/lib/klayout/klayout -b -v
# the packages KLayout's binaries link against: the image installs exactly these
RUN find /usr/lib/klayout -type f \( -name klayout -o -name 'strm*' -o -name '*.so*' \) -exec ldd {} + 2>/dev/null \
    | awk '/=> \//{print $3}' | sort -u | grep -v '^/usr/lib/klayout/' | xargs -r dpkg -S 2>/dev/null \
    | cut -d: -f1 | sort -u > /usr/lib/klayout/runtime-packages.txt \
 && cat /usr/lib/klayout/runtime-packages.txt

# --- the image ----------------------------------------------------------------------------------
FROM deps
ARG MAGIC_TAG=8.3.685
ARG NETGEN_TAG=1.5.325
ARG CVC_TAG=v1.1.7
ARG CF_PRECHECK=1.3.7
LABEL org.opencontainers.image.title="SiPath tools" \
      org.opencontainers.image.description="OpenROAD, Yosys, KLayout, Magic, Netgen, CVC, cf-precheck, Icarus, Verilator for SiPath" \
      org.opencontainers.image.source="https://github.com/shalan/sipath" \
      org.opencontainers.image.licenses="Apache-2.0"
COPY --from=klayout /usr/lib/klayout /usr/lib/klayout
# KLayout's runtime packages (as its build listed them), Ruby; Magic, Netgen and CVC build deps; simulators, lint
RUN apt-get update \
 && apt-get install -y --no-install-recommends ruby $(cat /usr/lib/klayout/runtime-packages.txt) \
      build-essential tcsh tcl-dev tk-dev libx11-dev libcairo2-dev libglu1-mesa-dev libncurses-dev m4 \
      autoconf automake autopoint libtool bison flex gawk iverilog verilator \
 && rm -rf /var/lib/apt/lists/*
COPY --from=orfs /OpenROAD-flow-scripts/tools/install /OpenROAD-flow-scripts/tools/install
RUN ln -s /usr/lib/klayout/klayout /usr/bin/klayout \
 && for t in strm2gds strm2oas strm2txt strmclip strmcmp strmxor; do ln -s /usr/lib/klayout/$t /usr/bin/$t; done
# Magic and Netgen are K&R-style C (`void f();` declares any arguments), which GCC 15's default C23 rejects:
# compiled as gnu17. Serial make for Magic: its recursive Makefile breaks the jobserver under -j
RUN git clone --depth 1 --branch "${MAGIC_TAG}" https://github.com/RTimothyEdwards/magic.git /tmp/magic \
 && cd /tmp/magic && ./configure --prefix=/usr/local CFLAGS="-O2 -std=gnu17" && make && make install && rm -rf /tmp/magic
RUN git clone --depth 1 --branch "${NETGEN_TAG}" https://github.com/RTimothyEdwards/netgen.git /tmp/netgen \
 && cd /tmp/netgen && ./configure --prefix=/usr/local CFLAGS="-O2 -std=gnu17" && make -j"$(nproc)" && make install \
 && rm -rf /tmp/netgen
RUN git clone --depth 1 --branch "${CVC_TAG}" https://github.com/d-m-bailey/cvc.git /tmp/cvc \
 && cd /tmp/cvc && autoreconf -i && ./configure --prefix=/usr/local --disable-nls && make -j"$(nproc)" \
 && make install && rm -rf /tmp/cvc
# cf-precheck in its own environment: it pins the klayout Python module to 0.29.12, which would replace ORFS's
# 0.30.13; with no wheel of 0.29.12 for this Python, pip builds it (curl, expat, png headers)
RUN apt-get update \
 && apt-get install -y --no-install-recommends libcurl4-openssl-dev libexpat1-dev libpng-dev zlib1g-dev \
 && rm -rf /var/lib/apt/lists/* \
 && python3 -m venv /opt/precheck && /opt/precheck/bin/pip install --no-cache-dir "cf-precheck==${CF_PRECHECK}" \
 && ln -s /opt/precheck/bin/cf-precheck /usr/local/bin/cf-precheck \
 && pip install --no-cache-dir pyyaml setuptools
# the ORFS sources stay only for their platform files
RUN cd /OpenROAD-flow-scripts && find . -mindepth 1 -maxdepth 1 ! -name flow ! -name tools ! -name env.sh -exec rm -rf {} + \
 && find tools -mindepth 1 -maxdepth 1 ! -name install -exec rm -rf {} + \
 && rm -rf flow/designs flow/tutorials \
 && chmod -R a+rX /OpenROAD-flow-scripts
ENV PATH=/OpenROAD-flow-scripts/tools/install/OpenROAD/bin:/OpenROAD-flow-scripts/tools/install/yosys/bin:$PATH
# every tool answers (versions are compared with sipath/toolchain.json by `sipath qualify`)
RUN openroad -version && yosys -V && yosys -Q -p "help read_slang" >/dev/null && klayout -b -v \
 && magic -dnull -noconsole --version && netgen -batch quit && command -v cvc_rv && cf-precheck --version \
 && iverilog -V 2>/dev/null | head -1 && verilator --version && python3 -c "import yaml"
# Exercise the frontend options used by synthesis and simulate with the bundled Icarus.
RUN printf '%s\n' 'module smoke; initial $finish; endmodule' > /tmp/smoke.v \
 && verilator --lint-only -Wall -Wno-fatal -Wfuture-BADVLTPRAGMA -Wwarn-BADVLTPRAGMA --top-module smoke /tmp/smoke.v \
 && iverilog -s smoke -o /tmp/smoke.vvp /tmp/smoke.v && vvp /tmp/smoke.vvp \
 && rm /tmp/smoke.v /tmp/smoke.vvp
WORKDIR /work
