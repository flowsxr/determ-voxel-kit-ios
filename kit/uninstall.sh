#!/bin/sh
# Remove the Determ Scan agent from the kit and put the vendor's Flowbit client back. Recordings are kept.
set -e
HERE="$(cd "$(dirname "$0")" && pwd)"; SSH="$HERE/tools/kit_ssh.sh"
"$SSH" sudo "systemctl disable --now determ-agent 2>/dev/null; docker kill determ_capture >/dev/null 2>&1; rm -f /etc/systemd/system/determ-agent.service; rm -rf /opt/determ-agent; systemctl daemon-reload; docker start determ_flowbit_client >/dev/null; echo removed"
echo "Removed. Recordings were left in /home/determtech/determ_scan/recordings on the kit."
