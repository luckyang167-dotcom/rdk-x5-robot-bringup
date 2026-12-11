#!/usr/bin/env bash
# One-time setup so Claude can reach the RDK X5 board over SSH without passwords.
# The USER runs this (it asks for the board password, which Claude must never type).
# Usage: bash setup_ssh.sh [BOARD_IP]     (without IP, the IP is read over the serial cable)
set -euo pipefail
DIR="$(cd "$(dirname "$0")" && pwd)"
KEY="$HOME/.ssh/id_ed25519_rdkx5"

echo "== 1/4 SSH key for the board"
if [[ -f $KEY ]]; then echo "key exists: $KEY"; else ssh-keygen -t ed25519 -N '' -C rdkx5 -f "$KEY"; fi

echo "== 2/4 Board address in ~/.ssh/config (Host rdkx5)"
python3 "$DIR/board.py" update-ip ${1:+"$1"}

echo "== 3/4 Install the key on the board (type the board password, default: sunrise)"
ssh-copy-id -i "$KEY.pub" rdkx5

echo "== 4/4 Passwordless sudo for user sunrise (type the board password again if asked)"
ssh -t rdkx5 'echo "sunrise ALL=(ALL) NOPASSWD: ALL" | sudo tee /etc/sudoers.d/90-sunrise-nopasswd >/dev/null \
  && sudo chmod 440 /etc/sudoers.d/90-sunrise-nopasswd \
  && sudo visudo -cf /etc/sudoers.d/90-sunrise-nopasswd'

echo "== Check"
python3 "$DIR/board.py" status
