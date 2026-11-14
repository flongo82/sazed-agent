#!/usr/bin/env bash
# A copy of coppermind every day, with a timer of your user (systemd): scripts/backup.py, into the
# folder set as [backup] directory in config.toml. If the computer is off at that hour, the copy
# is made soon after it starts again. The two unit files, which hold this folder's path, go to
# ~/.config/systemd/user/ and never into the repository.
# Usage: scripts/install-backup.sh            installs (or updates) the timer and makes a first copy
#        scripts/install-backup.sh --remove   removes the timer; the copies already made stay
# Logs: journalctl --user -u sazed-backup. Next copy: systemctl --user list-timers sazed-backup.timer
set -euo pipefail

AGENT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
UNIT_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"

if [ "${1:-}" = "--remove" ]; then
  systemctl --user disable --now sazed-backup.timer 2>/dev/null || true
  rm -f "$UNIT_DIR/sazed-backup.timer" "$UNIT_DIR/sazed-backup.service"
  systemctl --user daemon-reload
  echo "The daily copy of coppermind is off; the copies already made stay where they are."
  exit 0
fi

if [ ! -f "$AGENT_DIR/config.toml" ]; then
  echo "config.toml is missing: run scripts/setup.sh first." >&2
  exit 1
fi
if ! python3 -c 'import sys, tomllib; sys.exit(0 if (tomllib.load(open(sys.argv[1], "rb")).get("backup") or {}).get("directory") else 1)' \
    "$AGENT_DIR/config.toml"; then
  echo "Set the folder for the copies first, in config.toml:" >&2
  printf '  [backup]\n  directory = "/a/folder/that/a/cloud/client/syncs/sazed"\n' >&2
  exit 1
fi
case "$AGENT_DIR" in
  *\"*|*\\*|*%*|*$'\n'*)
    echo "This folder's path contains a character systemd cannot take here (\", \\ or %): move it." >&2
    exit 1 ;;
esac

mkdir -p "$UNIT_DIR"
cat > "$UNIT_DIR/sazed-backup.service.tmp" <<EOF
# Written by sazed-agent/scripts/install-backup.sh: run it again to update, --remove to remove.
[Unit]
Description=sazed-agent: a copy of coppermind

[Service]
Type=oneshot
Nice=10
ExecStart=/usr/bin/python3 "$AGENT_DIR/scripts/backup.py" "$AGENT_DIR/config.toml"
EOF
cat > "$UNIT_DIR/sazed-backup.timer.tmp" <<EOF
# Written by sazed-agent/scripts/install-backup.sh: run it again to update, --remove to remove.
[Unit]
Description=sazed-agent: a copy of coppermind every day

[Timer]
OnCalendar=daily
Persistent=true
RandomizedDelaySec=15min

[Install]
WantedBy=timers.target
EOF
mv "$UNIT_DIR/sazed-backup.service.tmp" "$UNIT_DIR/sazed-backup.service"
mv "$UNIT_DIR/sazed-backup.timer.tmp" "$UNIT_DIR/sazed-backup.timer"
systemctl --user daemon-reload
systemctl --user enable --now sazed-backup.timer >/dev/null 2>&1
# The first copy now, so that a mistake shows at once.
if ! systemctl --user start sazed-backup.service; then
  echo "The first copy failed: journalctl --user -u sazed-backup -n 20" >&2
  exit 1
fi
journalctl --user -u sazed-backup --since "-2min" --no-pager -o cat | grep "^Copy of coppermind" | tail -1
echo "A copy of coppermind is made every day. Next: $(systemctl --user show sazed-backup.timer -p NextElapseUSecRealtime --value)"
