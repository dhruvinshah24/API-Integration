#!/bin/sh
set -eu

# Validate identifier format to prevent SQL injection in role/database names
validate_ident() {
  case "$1" in
    ""|[0-9]*|*[!a-z0-9_]*)
      echo "Invalid PostgreSQL identifier: $1" >&2
      exit 1
      ;;
  esac
}

validate_ident "${APP_DB_USER}"
validate_ident "${POSTGRES_DB}"
validate_ident "${TEST_DB_NAME}"

psql -v ON_ERROR_STOP=1 --username "${POSTGRES_USER}" --dbname "${POSTGRES_DB}" \
  -v app_user="${APP_DB_USER}" \
  -v app_pass="${APP_DB_PASSWORD}" \
  -v main_db="${POSTGRES_DB}" \
  -v test_db="${TEST_DB_NAME}" <<'EOSQL'
SELECT CASE
  WHEN NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = :'app_user')
  THEN format('CREATE ROLE %I WITH LOGIN PASSWORD %L NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT', :'app_user', :'app_pass')
END \gexec

SELECT CASE
  WHEN NOT EXISTS (SELECT 1 FROM pg_database WHERE datname = :'test_db')
  THEN format('CREATE DATABASE %I OWNER %I', :'test_db', current_user)
END \gexec

SELECT format('GRANT CONNECT ON DATABASE %I TO %I', :'main_db', :'app_user') \gexec
SELECT format('GRANT CONNECT ON DATABASE %I TO %I', :'test_db', :'app_user') \gexec
EOSQL

for db in "${POSTGRES_DB}" "${TEST_DB_NAME}"; do
  psql -v ON_ERROR_STOP=1 --username "${POSTGRES_USER}" --dbname "${db}" \
    -v app_user="${APP_DB_USER}" <<'EOSQL'
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
SELECT format('GRANT USAGE ON SCHEMA public TO %I', :'app_user') \gexec
EOSQL
done
