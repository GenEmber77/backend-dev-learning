#!/usr/bin/env bash
# Seven Days to Python Backend on AWS: install the static site on an Ubuntu server that runs Caddy
# (your AWS Lightsail server, next to Meme Radar). Safe to run again; it updates and re-checks everything.
#
# From GitHub (recommended, turns on auto-deploy):
#   curl -fsSL https://raw.githubusercontent.com/GenEmber77/backend-dev-learning/main/deploy/install.sh -o bd-install.sh
#   sudo bash bd-install.sh backend.ortecplus.com
#
# From the deployment package (no GitHub access needed, no auto-deploy):
#   tar xzf backend-dev-learning-deploy.tar.gz && sudo bash backend-dev-learning/deploy/install.sh backend.ortecplus.com
#
# Options (environment variables):
#   BD_HTTPS=1        serve https://DOMAIN with a free Let's Encrypt certificate (open port 443 in the Lightsail firewall first)
#   BD_AUTODEPLOY=0   don't turn on auto-deploy (by default the server checks GitHub every 2 minutes and updates itself)
#   BD_BRANCH=main    branch to deploy
#
# What it touches: /opt/backend-dev-learning (the site), /etc/caddy/sites.d/backend-dev-learning.caddy (its own site block),
# one "import" line at the end of /etc/caddy/Caddyfile, and two systemd units for auto-deploy.
# It never changes the Meme Radar site block. If the new Caddy config doesn't validate, it puts the old one back.
# For tests only: BD_APP_DIR, BD_CADDY_DIR, BD_UNIT_DIR, BD_SYSTEMCTL, BD_CADDY, BD_REPO, BD_SKIP_PACKAGES, BD_HEALTH_URL.
set -euo pipefail

DOMAIN="${1:-}"
REPO="${BD_REPO:-https://github.com/GenEmber77/backend-dev-learning.git}"
BRANCH="${BD_BRANCH:-main}"
APP_DIR="${BD_APP_DIR:-/opt/backend-dev-learning}"
CADDY_DIR="${BD_CADDY_DIR:-/etc/caddy}"
UNIT_DIR="${BD_UNIT_DIR:-/etc/systemd/system}"
SYSTEMCTL="${BD_SYSTEMCTL:-systemctl}"
CADDY="${BD_CADDY:-caddy}"
HTTPS="${BD_HTTPS:-0}"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

say() { printf '\n\033[1m==> %s\033[0m\n' "$*"; }
die() { printf '\n\033[1;31mStopped: %s\033[0m\n' "$*" >&2; exit 1; }

[ "$(id -u)" = 0 ] || [ -n "${BD_APP_DIR:-}" ] || die "Run it with sudo: sudo bash $0 ${DOMAIN:-backend.ortecplus.com}"
[ -n "$DOMAIN" ] || die "Give the domain: sudo bash $0 backend.ortecplus.com"
[[ "$DOMAIN" =~ ^[A-Za-z0-9.-]+$ ]] || die "That doesn't look like a domain name: $DOMAIN"

# Package mode: this script sits in an unpacked deployment package (site/ next to deploy/, no .git).
PACKAGE_DIR=""
if [ -f "$HERE/../site/index.html" ] && [ ! -d "$HERE/../.git" ] && [ "$(cd "$HERE/.." && pwd)" != "$APP_DIR" ]; then
  PACKAGE_DIR="$(cd "$HERE/.." && pwd)"
fi

if [ "${BD_SKIP_PACKAGES:-0}" != 1 ]; then
  export DEBIAN_FRONTEND=noninteractive
  need=()
  command -v git >/dev/null 2>&1 || need+=(git)
  command -v curl >/dev/null 2>&1 || need+=(curl)
  if [ ${#need[@]} -gt 0 ]; then
    say "Installing ${need[*]}"
    apt-get update -y && apt-get install -y "${need[@]}"
  fi
  if ! command -v caddy >/dev/null 2>&1; then
    say "Installing Caddy (the web server)"
    apt-get install -y debian-keyring debian-archive-keyring apt-transport-https gnupg
    curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/gpg.key' | gpg --dearmor --yes -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
    curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt' > /etc/apt/sources.list.d/caddy-stable.list
    apt-get update -y && apt-get install -y caddy
  fi
fi

if [ -n "$PACKAGE_DIR" ]; then
  say "Copying the site from the package in $PACKAGE_DIR"
  mkdir -p "$APP_DIR"
  find "$APP_DIR" -mindepth 1 -delete
  cp -a "$PACKAGE_DIR/." "$APP_DIR/"
  BD_AUTODEPLOY=0
else
  say "Getting the site from GitHub ($BRANCH)"
  git config --global --add safe.directory "$APP_DIR" >/dev/null 2>&1 || true
  if [ -d "$APP_DIR/.git" ]; then
    git -C "$APP_DIR" fetch --depth 1 origin "$BRANCH"
    git -C "$APP_DIR" reset --hard FETCH_HEAD
  else
    [ ! -e "$APP_DIR" ] || [ -z "$(ls -A "$APP_DIR")" ] || die "$APP_DIR exists and isn't a git checkout. Move it away and run this again."
    git clone --depth 1 --branch "$BRANCH" "$REPO" "$APP_DIR"
  fi
fi
[ -f "$APP_DIR/site/index.html" ] || die "$APP_DIR/site/index.html is missing; the download didn't work."
chmod -R a+rX "$APP_DIR"

say "Setting up Caddy for $([ "$HTTPS" = 1 ] && echo "https" || echo "http")://$DOMAIN"
mkdir -p "$CADDY_DIR/sites.d"
printf '%s\n%s\n' "$DOMAIN" "$HTTPS" > "$APP_DIR/.deploy-settings"
bash "$APP_DIR/deploy/update.sh" --apply-config-only

if [ "${BD_AUTODEPLOY:-1}" != 0 ]; then
  say "Turning on auto-deploy (checks GitHub every 2 minutes)"
  cp "$APP_DIR/deploy/backend-dev-learning-update.service" "$APP_DIR/deploy/backend-dev-learning-update.timer" "$UNIT_DIR/"
  $SYSTEMCTL daemon-reload
  $SYSTEMCTL enable --now backend-dev-learning-update.timer
else
  $SYSTEMCTL disable --now backend-dev-learning-update.timer >/dev/null 2>&1 || true
  rm -f "$UNIT_DIR/backend-dev-learning-update.service" "$UNIT_DIR/backend-dev-learning-update.timer"
fi

say "Checking the site answers"
URL="${BD_HEALTH_URL:-http://127.0.0.1/}"
ok=0
for _ in 1 2 3 4 5; do
  if curl -fsS -m 5 -H "Host: $DOMAIN" "$URL" 2>/dev/null | grep -q "Seven Days to Python Backend on AWS"; then ok=1; break; fi
  sleep 1
done
if [ "$ok" = 1 ]; then
  say "Done. Open $([ "$HTTPS" = 1 ] && echo "https" || echo "http")://$DOMAIN"
else
  echo "Caddy is running but the site didn't answer on this server yet."
  echo "Check: sudo journalctl -u caddy -n 50   and   curl -H 'Host: $DOMAIN' http://127.0.0.1/"
fi
echo "DNS:        $DOMAIN needs an A record pointing at this server's static IP (same as gg.ortecplus.com)."
echo "Updates:    $( [ "${BD_AUTODEPLOY:-1}" != 0 ] && echo "automatic within 2 minutes of a push to $BRANCH" || echo "run this installer again with a newer package")"
echo "Update now: sudo bash $APP_DIR/deploy/update.sh"
echo "Log:        sudo journalctl -u backend-dev-learning-update -n 20"
