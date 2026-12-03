#!/usr/bin/env bash
# Renders ../docs.html (the technical documentation, http://localhost/docs) to PDF with headless Google
# Chrome: the whole document in the admin view, plus one file per sidebar group so a part can be shared
# on its own. Output lands in this folder, which the proxy serves at /docs/pdf/<file>.
# Run after every change to docs.html (see the "Keeping this document current" chapter and CLAUDE.md).
set -euo pipefail
cd "$(dirname "$0")"
CHROME="${CHROME:-/Applications/Google Chrome.app/Contents/MacOS/Google Chrome}"
if [ ! -x "$CHROME" ]; then
  echo "Google Chrome not found at: $CHROME  (set CHROME=/path/to/chrome)" >&2
  exit 1
fi
src="file://$(cd .. && pwd)/docs.html"

render() {  # $1 = output file, $2 = extra query (may be empty)
  "$CHROME" --headless=new --disable-gpu --hide-scrollbars --no-pdf-header-footer \
    --virtual-time-budget=5000 --print-to-pdf="$PWD/$1" "$src?print=1&audience=admin$2" >/dev/null 2>&1
  printf '%6s  %s\n' "$(du -h "$1" | cut -f1)" "$1"
}

render technical-documentation.pdf ""
i=0
for part in start-here architecture apps data operations reference; do
  i=$((i + 1))
  render "technical-documentation-$i-$part.pdf" "&part=$part"
done
echo "wrote $(ls -1 *.pdf | wc -l | tr -d ' ') PDFs to $PWD (served at /docs/pdf/)"
