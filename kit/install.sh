#!/bin/sh
# Install everything the Determ Scan app needs on the kit. Run on the Mac, with the kit connected by Ethernet
# (default address 192.168.2.2, set KIT_HOST for another):
#   ./kit/install.sh               the agent, plus 3D model building (about 150 MB, the kit needs internet)
#   ./kit/install.sh --texture     also photo-textured models (about 1.3 GB more)
#   ./kit/install.sh --no-models   the agent only
# Safe to run again, for example to update. Undo with ./kit/uninstall.sh
set -e
HERE="$(cd "$(dirname "$0")" && pwd)"; SSH="$HERE/tools/kit_ssh.sh"
MODELS=1; TEXTURE=0
for a in "$@"; do
  case "$a" in
    --texture) TEXTURE=1 ;;
    --no-models) MODELS=0 ;;
    -h|--help) sed -n 2,7p "$0"; exit 0 ;;
    *) echo "Unknown option $a. See ./kit/install.sh --help" >&2; exit 2 ;;
  esac
done
[ $TEXTURE = 1 ] && [ $MODELS = 0 ] && { echo "--texture needs 3D models; leave out --no-models." >&2; exit 2; }

echo "Connecting to the kit at ${KIT_HOST:-192.168.2.2}"
"$SSH" run true >/dev/null 2>&1 || {
  echo "Cannot reach the kit. Connect it to this Mac by Ethernet, power it on, wait a minute and try again." >&2
  echo "If it has another address: KIT_HOST=<address> ./kit/install.sh" >&2
  exit 1; }

echo "Installing the agent (Bluetooth, recording, live picture)"
LOCAL="$(mktemp -d)"; trap 'rm -rf "$LOCAL"' EXIT
mkdir -p "$LOCAL/kit" && cp -R "$HERE/agent" "$LOCAL/kit/" && cp "$HERE/determ-agent.service" "$HERE/setup_kit.sh" "$LOCAL/"
STAGE=/home/determtech/determ_scan/stage
"$SSH" run "rm -rf $STAGE"
"$SSH" push "$LOCAL" "$STAGE"
ok=0; "$SSH" sudo "sh $STAGE/setup_kit.sh $STAGE" || ok=$?
"$SSH" run "rm -rf $STAGE"
[ $ok = 0 ] || exit $ok

if [ $MODELS = 1 ]; then
  if "$SSH" run "curl -sfI -m 10 https://bootstrap.pypa.io >/dev/null"; then
    echo "Installing 3D model building"
    "$HERE/install_mesh.sh"
    if [ $TEXTURE = 1 ]; then echo "Installing photo texturing"; "$HERE/install_texture.sh"; fi
  else
    echo "The kit has no internet, so 3D model building was not installed. Recording and the live picture work."
    echo "To add it: join the kit to Wi-Fi from the app, then run ./kit/install.sh again."
  fi
fi

echo
echo "On the kit now:"
"$SSH" run "systemctl is-active -q determ-agent && echo \"  agent: running\" || echo \"  agent: NOT running\"
  [ -x /opt/determ-mesh-env/bin/python ] && echo \"  3D models: yes\" || echo \"  3D models: no\"
  [ -d /opt/determ-mesh-env/lib/python3.8/site-packages/torch ] && echo \"  photo texture: yes\" || echo \"  photo texture: no (./kit/install.sh --texture)\"" || true
echo "Recordings are kept in /home/determtech/determ_scan/recordings on the kit."
echo "Open the app and tap Find my kit."
