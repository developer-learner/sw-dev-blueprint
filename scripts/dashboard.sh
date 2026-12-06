#!/usr/bin/env bash
# dashboard.sh — build the CEO dashboard for an app and print its path (D-237).
#
#   scripts/swbp dashboard --app <app> [-- --open]
#
# The page (<app>/.measurement/dashboard.html) refreshes itself every 15 s
# and is rebuilt by orchestrate.sh and refreeze.sh as work goes on; this
# command builds it on demand (and opens it with --open on macOS).
set -euo pipefail
_self="$0"
while [ -L "$_self" ]; do
  _link="$(readlink "$_self")"
  case $_link in /*) _self="$_link" ;; *) _self="$(dirname "$_self")/$_link" ;; esac
done
PLANE_DIR="${SWBP_PLANE_SNAPSHOT:-$(cd "$(dirname "$_self")/.." && pwd -P)}"
cd "${SWBP_APP_ROOT:-$(cd "$(dirname "$0")/.." && pwd -P)}"
page=$(python3 "$PLANE_DIR/scripts/dashboard.py" .)
echo "dashboard: $page"
if [ "${1:-}" = "--open" ] && command -v open >/dev/null 2>&1; then
  open "$page"
fi
