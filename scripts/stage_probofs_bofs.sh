#!/bin/bash
# Stage the probofs BOF objects into the LazyOwn delivery layout.
#
# Copies every compiled <name>.x64.o from the probofs checkout into:
#   1. the Windows beacon client checkout (bof/probofs/<name>.x64.o) so
#      modules.bof_registry.find_client_artifact resolves bofs/probofs_*.yaml
#   2. sessions/temp_uploads/bofs/<name> so the C2 /bof/<name> endpoint
#      serves them immediately without a separate bof_stage run
#
# Run from the probofs checkout (lazyaddon execute_command) or with the
# checkout path as argument 1.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CHECKOUT="${1:-$REPO_ROOT/external/.exploit/probofs}"
BEACON_CHECKOUT="$REPO_ROOT/external/.exploit/beacon"
STAGING="$REPO_ROOT/sessions/temp_uploads/bofs"

if [ ! -d "$CHECKOUT" ]; then
    echo "probofs checkout missing: $CHECKOUT (install the probofs lazyaddon first)" >&2
    exit 1
fi

mkdir -p "$BEACON_CHECKOUT/bof/probofs" "$STAGING"
staged=0
for obj in "$CHECKOUT"/*.x64.o; do
    [ -e "$obj" ] || { echo "no compiled .x64.o files in $CHECKOUT" >&2; exit 1; }
    name="$(basename "${obj%.x64.o}")"
    target_name="probofs_${name}"
    cp -f "$obj" "$BEACON_CHECKOUT/bof/probofs/${target_name}.x64.o"
    cp -f "$obj" "$STAGING/$target_name"
    staged=$((staged + 1))
    echo "staged probofs_${name}"
done

echo "${staged} probofs BOF(s) staged to $BEACON_CHECKOUT/bof/probofs and $STAGING"
