#!/bin/sh
# Each migration once, in version order, then the passwords the roles were created without.
set -eu
export PGHOST=db PGUSER="$POSTGRES_USER" PGPASSWORD="$POSTGRES_PASSWORD"
run() { psql -v ON_ERROR_STOP=1 -q "$@"; }
[ "$(psql -d "$POSTGRES_DB" -Atc "SELECT 1 FROM pg_database WHERE datname='controlplane'")" = 1 ] || run -d "$POSTGRES_DB" -c "CREATE DATABASE controlplane"
run -d controlplane -c "CREATE TABLE IF NOT EXISTS deploy_migrations (name text PRIMARY KEY)"
for file in $(ls /migrations/V*.sql | sort -V); do
  name=$(basename "$file")
  [ -z "$(psql -d controlplane -Atc "SELECT 1 FROM deploy_migrations WHERE name='$name'")" ] || continue
  run -d controlplane -f "$file"
  run -d controlplane -c "INSERT INTO deploy_migrations VALUES ('$name')"
  echo "applied $name"
done
run -d controlplane -c "ALTER ROLE cp_reader PASSWORD '$(cat /secrets/grafana/cp_reader_password)'"
run -d controlplane -c "ALTER ROLE cp_writer PASSWORD '$(cat /secrets/cp_writer_password)'"
