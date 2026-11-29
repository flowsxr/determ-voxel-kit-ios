#!/bin/sh
# Runs on the kit, as root, from kit/install.sh: checks the kit has what the agent needs, installs the agent as the
# determ-agent service and waits until the app can find it over Bluetooth.   sh setup_kit.sh <stage dir>
STAGE="$1"
IMAGE=determtech/determ_flowbit_client:1.5.0

missing=""
need() { command -v "$1" >/dev/null 2>&1 || missing="$missing\n  $1 ($2)"; }
need python3 "runs the agent"
need bluetoothctl "BlueZ, for Bluetooth"
need hciconfig "resets the Bluetooth adapter"
need nmcli "NetworkManager, joins Wi-Fi for the app"
need gst-launch-1.0 "GStreamer, shrinks the live picture"
need docker "runs the camera in the vendor container"
python3 -c "import dbus, dbus.mainloop.glib" 2>/dev/null || missing="$missing\n  python3-dbus (Bluetooth from Python)"
python3 -c "from gi.repository import GLib" 2>/dev/null || missing="$missing\n  python3-gi (Bluetooth main loop)"
[ -z "$(docker images -q $IMAGE 2>/dev/null)" ] && missing="$missing\n  docker image $IMAGE (vendor camera software)"
systemctl list-unit-files bluetooth.service >/dev/null 2>&1 || missing="$missing\n  bluetooth.service"
if [ -n "$missing" ]; then
  printf "This kit is missing:$missing\nIs it a Determ Voxel kit with the vendor software as shipped?\n" >&2
  exit 3
fi

kill "$(cat /tmp/ble_spike.pid 2>/dev/null)" 2>/dev/null
systemctl stop determ-agent 2>/dev/null
rm -rf /opt/determ-agent && mkdir -p /opt/determ-agent/kit || exit 1
cp -r "$STAGE/kit/agent" /opt/determ-agent/kit/ && touch /opt/determ-agent/kit/__init__.py || exit 1
cp "$STAGE/determ-agent.service" /etc/systemd/system/ || exit 1
mkdir -p /home/determtech/determ_scan/recordings && chown determtech: /home/determtech/determ_scan /home/determtech/determ_scan/recordings
systemctl enable bluetooth >/dev/null 2>&1
systemctl is-active -q bluetooth || systemctl start bluetooth
systemctl daemon-reload
systemctl enable determ-agent >/dev/null 2>&1
since="$(date '+%Y-%m-%d %H:%M:%S')"
systemctl start determ-agent

# A Bluetooth adapter that has dropped out is reset by the agent after 30 s, so allow for that.
i=0
while [ $i -lt 90 ]; do
  if journalctl -u determ-agent --since "$since" -o cat 2>/dev/null | grep -q "advertising as"; then
    name="$(journalctl -u determ-agent --since "$since" -o cat | grep "advertising as" | tail -1 | sed 's/.*advertising as //')"
    echo "Agent running. The app will see this kit as $name."
    exit 0
  fi
  i=$((i + 3)); sleep 3
done
echo "The agent is installed but the kit is not showing up over Bluetooth yet. Last lines of its log:" >&2
journalctl -u determ-agent --since "$since" -n 15 --no-pager -o cat >&2
echo "Restart the kit and run the installer again. If it still fails, send these lines to Determ." >&2
exit 4
