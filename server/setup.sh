#!/usr/bin/env bash
# One-time setup of the jobwatch Workday checker on a Debian/Ubuntu server
# (for example a free Google Cloud e2-micro VM). See README, "Workday checker".
#
# Usage, in the server's SSH window:
#   curl -fsSL https://raw.githubusercontent.com/OWNER/REPO/main/server/setup.sh | bash -s OWNER/REPO
set -euo pipefail
REPO="${1:?usage: setup.sh OWNER/REPO   (your GitHub username / repository name)}"
DIR="$HOME/jobwatch"
ENV_FILE="$HOME/.config/jobwatch.env"

echo "== 1/5 Installing git and Python"
sudo apt-get update -qq
sudo apt-get install -y -qq git python3 curl >/dev/null
python3 -c 'import sys; assert sys.version_info >= (3, 11), "this server needs Python 3.11 or newer"'

echo "== 2/5 Checking that Workday answers this server"
tmp="$(mktemp -d)"
curl -fsSL "https://raw.githubusercontent.com/$REPO/main/jobwatch.py" -o "$tmp/jobwatch.py"
curl -fsSL "https://raw.githubusercontent.com/$REPO/main/config.toml" -o "$tmp/config.toml"
out="$(python3 "$tmp/jobwatch.py" --config "$tmp/config.toml" --check --only "workday:cisco" 2>/dev/null || true)"
echo "$out"
if ! grep -q "^OK" <<<"$out"; then
  echo
  echo "Workday is refusing this server too, so it can't help. Nothing was installed beyond git/Python."
  echo "Delete this VM (to stay within the free tier) and see README 'Workday checker' for other options."
  exit 1
fi

echo "== 3/5 Your details (kept only on this server)"
read -rp "ntfy topic (exactly the same as your NTFY_TOPIC secret): " TOPIC < /dev/tty
read -rsp "GitHub token for $REPO (Contents: Read and write), input hidden: " TOKEN < /dev/tty
echo
umask 077
mkdir -p "$(dirname "$ENV_FILE")"
printf 'NTFY_TOPIC=%s\n' "$TOPIC" > "$ENV_FILE"
git config --global credential.helper store
printf 'https://x-access-token:%s@github.com\n' "$TOKEN" > "$HOME/.git-credentials"
git config --global user.name "jobwatch-workday-checker"
git config --global user.email "jobwatch-workday-checker@users.noreply.github.com"
umask 022

echo "== 4/5 Downloading jobwatch and checking the token"
[ -d "$DIR/.git" ] || git clone -q "https://github.com/$REPO.git" "$DIR"
if ! git -C "$DIR" push --dry-run -q origin HEAD:main 2>/dev/null; then
  echo "The token can't push to $REPO. Make a fine-grained token with access to this repository and"
  echo "Repository permissions -> Contents: Read and write, then run this script again."
  exit 1
fi

echo "== 5/5 Installing the 15-minute timer"
sudo tee /etc/systemd/system/jobwatch-workday.service >/dev/null <<EOF
[Unit]
Description=jobwatch Workday checker
After=network-online.target
Wants=network-online.target

[Service]
Type=oneshot
User=$USER
EnvironmentFile=$ENV_FILE
ExecStart=/bin/bash $DIR/server/run_workday.sh
TimeoutStartSec=600
EOF
sudo tee /etc/systemd/system/jobwatch-workday.timer >/dev/null <<EOF
[Unit]
Description=Run the jobwatch Workday checker every 15 minutes

[Timer]
OnBootSec=2min
OnUnitActiveSec=15min
Persistent=true

[Install]
WantedBy=timers.target
EOF
sudo systemctl daemon-reload
sudo systemctl enable --now jobwatch-workday.timer >/dev/null

echo "== First run (saves the Workday jobs already open, then sends one 'jobwatch is live' notification)"
sudo systemctl start jobwatch-workday.service || true
journalctl -u jobwatch-workday.service -n 15 --no-pager -o cat
echo
echo "Done. It now runs every 15 minutes, also after reboots."
echo "Last step: in GitHub, add the repository variable JOBWATCH_SKIP_TYPES = workday (see README)."
