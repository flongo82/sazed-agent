#!/usr/bin/env bash
# Brings the links (and the text notes) of a WhatsApp chat export into coppermind, each with the
# date it had on WhatsApp, without touching the Telegram chat: no reactions, no notices. The agent
# reads them afterwards, after whatever arrives from the chat and a few per minute.
#
# The agent must not run while the import writes: if it runs as a service, this script stops it,
# imports and starts it again (also for --dry-run and when the import fails). The export is
# mounted read-only and the container has no network.
#
# Usage: scripts/import-whatsapp.sh <export.zip|export.txt> [--dry-run] [--remove]
#                                   [--sender NAME | --all-senders] [--chat ID]
#   --dry-run       only counts what would be brought, writes nothing
#   --remove        takes back what an earlier import of the same export brought
#   --sender NAME   only the messages of this sender (asked for when several people wrote)
#   --all-senders   the messages of everyone in the chat
#   --chat ID       the user's Telegram chat, when the journal knows more than one
set -euo pipefail

AGENT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
if [ $# -lt 1 ] || [ ! -f "$1" ]; then
  echo "Usage: scripts/import-whatsapp.sh <export.zip|export.txt> [--dry-run] [--remove] [--sender NAME | --all-senders] [--chat ID]" >&2
  exit 1
fi
export_file="$(realpath "$1")"
shift
case "$export_file" in
  *:*) echo "The path of the export holds a colon, which a container mount cannot take: rename the file." >&2; exit 1 ;;
esac
for needed in "$AGENT_DIR/config.toml" "$AGENT_DIR/data"; do
  [ -e "$needed" ] || { echo "$needed is missing: run scripts/setup.sh first." >&2; exit 1; }
done
if ! podman image exists sazed-agent; then
  "$AGENT_DIR/scripts/build.sh"
fi

if command -v systemctl >/dev/null && systemctl --user is-active --quiet sazed-agent.service 2>/dev/null; then
  echo "Stopping the agent for the import; it starts again right after."
  systemctl --user stop sazed-agent.service
  trap 'systemctl --user start sazed-agent.service && echo "The agent is running again."' EXIT
fi

podman run --rm --name sazed-agent-import --replace --userns keep-id --tz local --network none \
  --volume "$AGENT_DIR/config.toml:/app/config.toml:ro" \
  --volume "$AGENT_DIR/data:/app/data" \
  --volume "$export_file:/import/chat:ro" \
  sazed-agent import-whatsapp /import/chat "$@"
