#!/usr/bin/env bash
# Copies index.html out of the plane-frontend image in use and adds one script tag that puts an
# 9-dot app launcher in Plane's top bar and an "Org chart" item in its sidebar (static/apps.js, served at /apps/launcher.js).
# Run again after every Plane upgrade: the copy must match the image's asset file names.
set -euo pipefail
cd "$(dirname "$0")"
release=$(grep -E '^APP_RELEASE=' ../plane.env | cut -d= -f2)
image="${1:-makeplane/plane-frontend:${release:-stable}}"
cid=$(docker create "$image")
trap 'docker rm -f "$cid" >/dev/null' EXIT
docker cp "$cid:/usr/share/caddy/html/index.html" index.html.orig
python3 - <<'PY'
tag = '<script src="/apps/launcher.js" defer></script>'
s = open("index.html.orig", encoding="utf-8").read()
if "</head>" not in s:
    raise SystemExit("index.html has no </head>; the frontend image changed shape, inspect it")
if tag not in s:
    s = s.replace("</head>", tag + "</head>", 1)
open("index.html", "w", encoding="utf-8").write(s)
PY
echo "wrote $(pwd)/index.html from $image"
