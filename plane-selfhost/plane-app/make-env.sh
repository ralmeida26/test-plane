#!/usr/bin/env bash
# Creates plane-app/plane.env from plane.env.example with fresh random secrets.
# plane.env is not committed to git (it holds the secrets); run this once on a new machine,
# from plane-selfhost/:  plane-app/make-env.sh
# It refuses to overwrite an existing plane.env.
set -euo pipefail
cd "$(dirname "$0")"
if [ -f plane.env ]; then
  echo "plane.env already exists; move it away first if you really want a new one" >&2
  exit 1
fi
if ! command -v openssl >/dev/null; then
  echo "openssl not found; it is needed to generate the secrets" >&2
  exit 1
fi
gen() { openssl rand -hex "$1"; }
secret_key=$(gen 32)
live_key=$(gen 32)
aws_id=$(gen 10)
aws_secret=$(gen 20)
sed -e "s|__SECRET_KEY__|$secret_key|" \
    -e "s|__LIVE_SERVER_SECRET_KEY__|$live_key|" \
    -e "s|__AWS_ACCESS_KEY_ID__|$aws_id|" \
    -e "s|__AWS_SECRET_ACCESS_KEY__|$aws_secret|" \
    -e '/^# Copy of plane.env with the generated secrets/d' \
    -e '/^# plane-app\/make-env.sh turns it into plane.env/d' \
    plane.env.example > plane.env
if grep -q '__[A-Z_]*__' plane.env; then
  echo "a placeholder was left unfilled in plane.env:" >&2
  grep -n '__[A-Z_]*__' plane.env >&2
  exit 1
fi
echo "wrote $(pwd)/plane.env (APP_RELEASE=$(grep '^APP_RELEASE=' plane.env | cut -d= -f2))"
