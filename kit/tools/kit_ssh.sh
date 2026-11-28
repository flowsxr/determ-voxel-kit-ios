#!/bin/sh
# Run a command on the kit, or copy files to it, using the vendor default login (same method as voxel_viewer.py).
#   kit_ssh.sh run '<command>'            kit_ssh.sh sudo '<command>'
#   kit_ssh.sh push <local dir> <remote dir>     kit_ssh.sh pull <remote dir> <local dir>
HOST="${KIT_HOST:-192.168.2.2}"; USER_="determtech"; PASS="determtech"
ASK="$(mktemp -t askpass)"; printf '#!/bin/sh\necho %s\n' "$PASS" > "$ASK"; chmod 700 "$ASK"
trap 'rm -f "$ASK"' EXIT
OPTS="-o StrictHostKeyChecking=accept-new -o PreferredAuthentications=password -o PubkeyAuthentication=no -o ConnectTimeout=8 "
export SSH_ASKPASS="$ASK" SSH_ASKPASS_REQUIRE=force
case "$1" in
  run)  ssh $OPTS "$USER_@$HOST" "$2" ;;
  sudo) ssh $OPTS "$USER_@$HOST" "echo $PASS | sudo -S -p '' sh -c '$2'" ;;
  push) ssh $OPTS "$USER_@$HOST" "mkdir -p '$3'" && COPYFILE_DISABLE=1 tar --no-xattrs -C "$2" --exclude __pycache__ --exclude .DS_Store -cf - . | ssh $OPTS "$USER_@$HOST" "tar -C '$3' -xf -" ;;
  pull) mkdir -p "$3" && ssh $OPTS "$USER_@$HOST" "tar -C '$2' -cf - ." | tar -C "$3" -xf - ;;
  *) echo "usage: kit_ssh.sh run|sudo|push|pull ..." >&2; exit 2 ;;
esac
