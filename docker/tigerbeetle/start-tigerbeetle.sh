set -eu
data_file=/data/0_0.tigerbeetle
mode="${TIGERBEETLE_DEVELOPMENT---development}"
mkdir -p /data
if [ ! -f "$data_file" ]; then
  /tigerbeetle format --cluster=0 --replica=0 --replica-count=1 $mode "$data_file"
fi
if [ -n "${HAATLY_TIGERBEETLE_CACHE_GRID:-}" ]; then
  exec /tigerbeetle start --addresses=0.0.0.0:3000 $mode --cache-grid="$HAATLY_TIGERBEETLE_CACHE_GRID" "$data_file"
fi
exec /tigerbeetle start --addresses=0.0.0.0:3000 $mode "$data_file"
