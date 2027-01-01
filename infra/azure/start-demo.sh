#!/bin/sh
# Entry point of the demo image (Dockerfile.demo): starts a private Postgres inside the
# container, then the API. The data directory is new on every start and only reachable from
# inside the container; the API loads the sample documents into it (DEMO=true).
set -eu
PGBIN=$(ls -d /usr/lib/postgresql/*/bin | sort -V | tail -1)
export PGDATA=/tmp/pgdata
"$PGBIN/initdb" --username=app --auth=trust --no-sync -D "$PGDATA" >/dev/null
"$PGBIN/pg_ctl" -D "$PGDATA" -w -l /tmp/postgres.log \
  -o "-c listen_addresses=localhost -c unix_socket_directories=/tmp -c fsync=off" start >/dev/null
"$PGBIN/createdb" --host=localhost --username=app rag
# The ingress in front sets X-Forwarded-For; the per-visitor rate limit keys on it.
exec uvicorn app.api:app --host 0.0.0.0 --port 8000 --proxy-headers --forwarded-allow-ips '*'
