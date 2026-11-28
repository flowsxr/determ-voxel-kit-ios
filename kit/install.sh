#!/bin/sh
# Install the Determ Scan agent on the kit. Run on the Mac, with the kit reachable (default 192.168.2.2):
#   ./kit/install.sh            undo with ./kit/uninstall.sh
set -e
HERE="$(cd "$(dirname "$0")" && pwd)"; SSH="$HERE/tools/kit_ssh.sh"
STAGE=/home/determtech/determ_scan/stage
"$SSH" run "rm -rf $STAGE && mkdir -p $STAGE/kit"
"$SSH" push "$HERE/agent" "$STAGE/kit/agent"
"$SSH" push "$HERE" "$STAGE/unit" >/dev/null 2>&1 || true
"$SSH" sudo "kill \$(cat /tmp/ble_spike.pid 2>/dev/null) 2>/dev/null; systemctl stop determ-agent 2>/dev/null; rm -rf /opt/determ-agent && mkdir -p /opt/determ-agent/kit && cp -r $STAGE/kit/agent /opt/determ-agent/kit/ && touch /opt/determ-agent/kit/__init__.py && cp $STAGE/unit/determ-agent.service /etc/systemd/system/ && mkdir -p /home/determtech/determ_scan/recordings && systemctl daemon-reload && systemctl enable --now determ-agent && sleep 6 && systemctl is-active determ-agent && journalctl -u determ-agent -n 8 --no-pager -o cat"
"$SSH" run "rm -rf $STAGE"
echo "Installed. Recordings are kept in /home/determtech/determ_scan/recordings on the kit."
