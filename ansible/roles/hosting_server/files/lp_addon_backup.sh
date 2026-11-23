#!/bin/sh
# Managed by Launchpad (role: hosting_server). Daily backup of every add-on container (Phase 18D):
# PostgreSQL with pg_dump, Redis with a snapshot copy. Kept for $1 days (default 7) in /srv/launchpad/backups/<container>.
set -eu
KEEP="${1:-7}"
for c in $(docker ps --filter label=launchpad.addon --format '{{.Names}}'); do
  kind=$(docker inspect -f '{{index .Config.Labels "launchpad.addon"}}' "$c")
  dir="/srv/launchpad/backups/$c"
  mkdir -p "$dir"
  chmod 700 "$dir"
  ts=$(date +%Y%m%d-%H%M%S)
  if [ "$kind" = "postgres" ]; then
    docker exec "$c" pg_dump -U app app | gzip > "$dir/$ts.sql.gz.part" && mv "$dir/$ts.sql.gz.part" "$dir/$ts.sql.gz"
  elif [ "$kind" = "redis" ]; then
    docker exec "$c" sh -c 'redis-cli -a "$REDIS_PASSWORD" --no-auth-warning SAVE' > /dev/null
    docker cp "$c:/data/dump.rdb" "$dir/$ts.rdb"
  fi
  find "$dir" -type f -mtime +"$KEEP" -delete
done
