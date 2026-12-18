#!/bin/bash
set -euo pipefail
# If udisks mounted the stick as USB-FLESH-N1 because USB-FLESH-N was occupied,
# re-expose the canonical path /media/aero/USB-FLESH-N (bind) and fix ~/PyProject.
SRC=/media/aero/USB-FLESH-N1
DST=/media/aero/USB-FLESH-N
if ! mountpoint -q "$SRC"; then
  echo "USB-FLESH-N1 not mounted; nothing to fix"
  exit 0
fi
if mountpoint -q "$DST"; then
  echo "USB-FLESH-N already mounted"
else
  if [ -e "$DST" ] && ! mountpoint -q "$DST"; then
    mv "$DST" "/media/aero/USB-FLESH-N.stale-$(date +%Y%m%d%H%M%S)"
  fi
  mkdir -p "$DST"
  mount --bind "$SRC" "$DST"
fi
ln -sfn /media/aero/USB-FLESH-N/PyProject /home/aero/PyProject
echo "ok: $(readlink -f /home/aero/PyProject)"
