#!/usr/bin/env bash
# Puts the platform on an Ubuntu 24.04 server, with HTTPS, restarts and daily backups.
#   sudo bash setup.sh app.example.com
# Run it again at any time to update. Your keys and data are kept.
set -euo pipefail

domain=${1:-}
repo=${REPO:-https://github.com/sagarsaikollaai-alt/voice-platform}
app=/opt/voice-platform
if [[ ! $domain =~ ^([a-z0-9-]+\.)+[a-z]{2,}$ ]]; then echo "Add your address, such as: bash setup.sh app.example.com"; exit 1; fi
if [[ $EUID -ne 0 ]]; then echo "Run this as root: sudo bash setup.sh $domain"; exit 1; fi

echo "1/5 Installing system packages"
export DEBIAN_FRONTEND=noninteractive
apt-get update -q >/dev/null
apt-get install -yq python3-venv git caddy >/dev/null

echo "2/5 Getting the platform"
if [[ -d $app/.git ]]; then git -C "$app" pull -q --ff-only; else git clone -q "$repo" "$app"; fi
id voiceapp &>/dev/null || useradd --system --home-dir "$app/data" --shell /usr/sbin/nologin --user-group voiceapp
install -d -o voiceapp -g voiceapp -m 700 "$app/data" /var/backups/voice-platform
[[ -x $app/.venv/bin/python ]] || python3 -m venv "$app/.venv"
"$app/.venv/bin/pip" install -q --disable-pip-version-check -r "$app/requirements.txt"

echo "3/5 Settings"
env=$app/.env
[[ -f $env ]] || { umask 027; printf 'CLAUDE_MODEL=claude-haiku-5-5\nSTT_PROVIDER=elevenlabs\n' >"$env"; }
chown root:voiceapp "$env"; chmod 640 "$env"
has() { grep -q "^$1=." "$env"; }
put() { sed -i "/^$1=/d" "$env"; printf "%s='%s'\n" "$1" "$2" >>"$env"; }
put PUBLIC_URL "https://$domain"
has META_VERIFY_TOKEN || put META_VERIFY_TOKEN "$(openssl rand -hex 16)"
ask() {  # name, what to show
  local value
  has "$1" && return
  read -rsp "  $2 (Enter to skip): " value </dev/tty; echo
  value=$(tr -d "[:space:]'" <<<"$value")
  if [[ -n $value ]]; then put "$1" "$value"; fi
}
if [[ -z ${NO_QUESTIONS:-} ]]; then
  echo "  Paste each key and press Enter. Nothing shows while you paste."
  ask ANTHROPIC_API_KEY "Claude API key"
  ask ELEVEN_API_KEY "ElevenLabs API key"
  ask LIVEKIT_URL "LiveKit URL, starting with wss://"
  ask LIVEKIT_API_KEY "LiveKit API key"
  ask LIVEKIT_API_SECRET "LiveKit API secret"
  ask RAZORPAY_KEY_ID "Razorpay key ID"
  ask RAZORPAY_KEY_SECRET "Razorpay key secret"
  ask RAZORPAY_WEBHOOK_SECRET "Razorpay webhook secret"
  ask META_APP_SECRET "Meta app secret"
fi

echo "4/5 Starting the platform"
cat >/etc/systemd/system/voice-platform.service <<UNIT
[Unit]
Description=Voice platform
After=network-online.target
Wants=network-online.target

[Service]
User=voiceapp
WorkingDirectory=$app
Environment=HOME=$app/data PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
ExecStart=$app/.venv/bin/python run.py
Restart=always
RestartSec=5
KillMode=mixed
NoNewPrivileges=yes
ProtectSystem=strict
ReadWritePaths=$app/data
PrivateTmp=yes

[Install]
WantedBy=multi-user.target
UNIT
cat >/etc/cron.daily/voice-platform-backup <<BACKUP
#!/bin/sh
# Keeps 14 days of the database and the key that protects saved tokens.
exec runuser -u voiceapp -- $app/.venv/bin/python $app/deploy/backup.py $app/data /var/backups/voice-platform
BACKUP
chmod 755 /etc/cron.daily/voice-platform-backup
systemctl daemon-reload
systemctl enable -q voice-platform
systemctl restart voice-platform

echo "5/5 Turning on HTTPS"
caddyfile=/etc/caddy/Caddyfile
if [[ -f $caddyfile ]] && ! grep -q "voice-platform" "$caddyfile"; then cp "$caddyfile" "$caddyfile.before-voice-platform"; fi
cat >"$caddyfile" <<CADDY
# voice-platform: written by deploy/setup.sh
$domain {
	encode gzip
	reverse_proxy 127.0.0.1:8000
}
CADDY
systemctl enable -q caddy
systemctl reload-or-restart caddy
if command -v ufw >/dev/null && ufw status | grep -q "Status: active"; then ufw allow 80,443/tcp >/dev/null; fi

for _ in $(seq 30); do curl -fs -o /dev/null http://127.0.0.1:8000/api/public && break; sleep 1; done
if ! curl -fs -o /dev/null http://127.0.0.1:8000/api/public; then
  echo "The platform didn't start. To see why: journalctl -u voice-platform -n 50"; exit 1
fi
echo
echo "The platform is running at https://$domain"
(cd "$app" && runuser -u voiceapp -- env PYTHONDONTWRITEBYTECODE=1 "$app/.venv/bin/python" run.py --owner-link)
echo "Meta webhook verify token: $(sed -n "s/^META_VERIFY_TOKEN='\(.*\)'/\1/p" "$env")"
echo "If the page doesn't open, check that $domain points to this server and ports 80 and 443 are open."
