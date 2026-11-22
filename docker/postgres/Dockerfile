FROM postgis/postgis:16-3.5
ARG WALG_VERSION=v3.0.10
ARG WALG_SHA256=5dac31ca337fda10a0e22cf722ee751cd64d4b972fb99fe3cedac1f73f5a2fa4
RUN apt-get update \
    && apt-get install --yes --no-install-recommends ca-certificates curl \
    && curl -fsSL -o /tmp/wal-g.tar.gz \
        "https://github.com/wal-g/wal-g/releases/download/${WALG_VERSION}/wal-g-pg-22.04-amd64.tar.gz" \
    && echo "${WALG_SHA256}  /tmp/wal-g.tar.gz" | sha256sum --check - \
    && tar -xzf /tmp/wal-g.tar.gz -C /tmp \
    && install -m 0755 /tmp/wal-g-pg-22.04-amd64 /usr/local/bin/wal-g \
    && rm -rf /tmp/wal-g* /var/lib/apt/lists/* \
    && apt-get purge --yes curl \
    && apt-get autoremove --yes
