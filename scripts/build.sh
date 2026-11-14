#!/usr/bin/env bash
# Builds the sazed-agent image with Podman (rootless). Remove it with: podman rmi sazed-agent
# The images of earlier builds, left without a name, go away (those of this agent only, by their
# label); one that a container still uses (the service, until restarted) goes with the next build.
set -euo pipefail

AGENT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
podman build --tag sazed-agent --file "$AGENT_DIR/Containerfile" "$AGENT_DIR"
podman image prune --force --filter label=sazed.component=agent >/dev/null
if command -v systemctl >/dev/null && systemctl --user is-active --quiet sazed-agent.service 2>/dev/null; then
  echo "The agent service still runs the previous image: systemctl --user restart sazed-agent"
fi
