FROM alpine:3.20 AS fetch
ADD --checksum=sha256:5d183508d508f5468abb6264471df424aaddfd9a8b960827af2adb2cbe345cee \
    https://github.com/wal-g/wal-g/releases/download/v3.0.10/wal-g-pg-20.04-amd64.tar.gz \
    /tmp/wal-g.tar.gz
RUN tar -xzf /tmp/wal-g.tar.gz -C /tmp && mv /tmp/wal-g-pg-20.04-amd64 /tmp/wal-g

FROM postgis/postgis:16-3.5
COPY --from=fetch --chmod=0755 /tmp/wal-g /usr/local/bin/wal-g
