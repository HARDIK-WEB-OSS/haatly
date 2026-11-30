#!/bin/sh
set -eu
: "${HAATLY_S3_ACCESS_KEY:?set HAATLY_S3_ACCESS_KEY}"
: "${HAATLY_S3_SECRET_KEY:?set HAATLY_S3_SECRET_KEY}"
mkdir -p /etc/seaweedfs
umask 077
printf '{"identities":[{"name":"haatly","credentials":[{"accessKey":"%s","secretKey":"%s"}],"actions":["Admin","Read","Write","List","Tagging"]}]}' \
    "$HAATLY_S3_ACCESS_KEY" "$HAATLY_S3_SECRET_KEY" > /etc/seaweedfs/s3.json
exec weed server -dir=/data -s3 -s3.port=8333 -s3.config=/etc/seaweedfs/s3.json \
    -master.volumeSizeLimitMB=1024 -volume.max=0
