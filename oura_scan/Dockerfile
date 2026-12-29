FROM rust:1.101.0-slim-trixie AS build
# open_oura main on 8 December 2026, pinned so that rebuilds use the same code
ARG OPEN_OURA_COMMIT=ef5d6c3ac1b22e320a096dcfe4480fc10907ef6f
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates git libdbus-1-dev pkg-config \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /src
RUN git init -q . \
    && git fetch -q --depth 1 https://github.com/Th0rgal/open_oura "$OPEN_OURA_COMMIT" \
    && git checkout -q FETCH_HEAD
# No LTO and two jobs at a time: gentler on a laptop that is also running Home Assistant
ENV CARGO_PROFILE_RELEASE_LTO=off CARGO_BUILD_JOBS=2
RUN cargo build --release --locked -p oura-cli \
    && cargo build --release --locked -p oura-link --example rawscan

FROM debian:trixie-slim
RUN apt-get update \
    && apt-get install -y --no-install-recommends dbus-bin jq libdbus-1-3 \
    && rm -rf /var/lib/apt/lists/*
COPY --from=build /src/target/release/oura /src/target/release/examples/rawscan /usr/local/bin/
COPY run.sh /run.sh
RUN chmod +x /run.sh
CMD ["/run.sh"]
