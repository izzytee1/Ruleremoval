#!/usr/bin/env bash
# PostgreSQL logical backup, streamed directly into public-key encryption.
# Caller supplies an isolated service definition and a trusted GPG public key.
set -euo pipefail
umask 077
if [[ $# != 2 ]]; then
  printf 'Usage: %s ABSOLUTE_OUTPUT_FILE GPG_RECIPIENT_FINGERPRINT\n' "$0" >&2
  exit 2
fi
output=$1
recipient=$2
[[ "$output" == /* && "$output" == *.dump.gpg ]] || { echo 'Use an absolute .dump.gpg output path' >&2; exit 2; }
[[ "$recipient" =~ ^([[:xdigit:]]{40}|[[:xdigit:]]{64})$ ]] || { echo 'A full recipient key fingerprint is required' >&2; exit 2; }
: "${PGSERVICE:?Set PGSERVICE to the intended backup database service}"
: "${PGSERVICEFILE:?Set PGSERVICEFILE to the private service configuration}"
[[ "$PGSERVICE" =~ ^[A-Za-z0-9_.-]+$ ]] || { echo 'Invalid database service name' >&2; exit 2; }
[[ -f "$PGSERVICEFILE" ]] || { echo 'Service configuration missing' >&2; exit 2; }
[[ -d "$(dirname -- "$output")" && ! -e "$output" && ! -L "$output" ]] || { echo 'Output directory missing or target already exists' >&2; exit 2; }
command -v pg_dump >/dev/null
command -v gpg >/dev/null
# GPG must accept the explicitly selected trusted key; do not disable trust checks.
# No plaintext archive is written to disk. No credentials are placed in arguments.
tmp=$(mktemp -- "${output}.partial.XXXXXXXX")
trap 'rm -f -- "$tmp"' EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
pg_dump --format=custom --no-password --dbname="service=$PGSERVICE" | gpg --batch --yes --recipient "$recipient" --encrypt > "$tmp"
[[ -s "$tmp" ]] || { echo 'Empty encrypted backup' >&2; exit 1; }
# Atomic publication, refusing replacement even if another process created the target.
ln -- "$tmp" "$output"
printf 'Encrypted backup created: %s\n' "$output"
