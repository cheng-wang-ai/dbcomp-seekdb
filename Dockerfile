# Build from the checked-in C++17 sources with the Ubuntu 24.04 compiler.
# The base digest and compiler package version are pinned; no third-party
# database/index library is downloaded or linked.
FROM ubuntu@sha256:786a8b558f7be160c6c8c4a54f9a57274f3b4fb1491cf65146521ae77ff1dc54 AS build

ENV DEBIAN_FRONTEND=noninteractive
ENV LC_ALL=C
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        g++-13=13.3.0-6ubuntu2~24.04.1 \
        make=4.3-4.1build2 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /src
COPY Makefile ./
COPY src ./src
RUN make -j1 STATIC=1 CXX=g++-13 \
    && mkdir -p /rootfs/app /rootfs/data \
    && cp build/minivectordb /rootfs/app/minivectordb

# A statically linked binary keeps the runtime image dependency-free.  The
# judge mounts a writable volume at /data and runs the container with a
# read-only root filesystem.
FROM scratch
COPY --from=build /rootfs/ /
WORKDIR /app
ENTRYPOINT ["/app/minivectordb", "--data-dir", "/data"]
