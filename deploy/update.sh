#!/usr/bin/env bash
# Seven Days to Python Backend on AWS: get the latest site from GitHub and make sure Caddy serves it.
#   sudo bash /opt/backend-dev-learning/deploy/update.sh          update now (prints what happened)
#   (the backend-dev-learning-update timer runs it with --quiet every 2 minutes)
#
# Every run also checks that /etc/caddy/Caddyfile still imports the sites.d folder. Meme Radar's own
# installer rewrites that file, so this puts the import line back if it went missing.
# Caddy config changes are validated first; if validation fails the previous config is restored.
set -euo pipefail
APP_DIR="${BD_APP_DIR:-/opt/backend-dev-learning}"
CADDY_DIR="${BD_CADDY_DIR:-/etc/caddy}"
SYSTEMCTL="${BD_SYSTEMCTL:-systemctl}"
CADDY="${BD_CADDY:-caddy}"
BRANCH="${BD_BRANCH:-main}"
LOCK="${BD_LOCK:-/run/lock/backend-dev-learning-update.lock}"
IMPORT_LINE="import $CADDY_DIR/sites.d/*.caddy"
MODE="${1:-}"
[ "$(id -u)" = 0 ] || [ -n "${BD_APP_DIR:-}" ] || exec sudo bash "$0" "$@"

log() { [ "$MODE" = --quiet ] || echo "$*"; }

apply_config() {
  [ -f "$APP_DIR/.deploy-settings" ] || { echo "No $APP_DIR/.deploy-settings: run deploy/install.sh first."; return 1; }
  local domain https address site_file new main changed=0 backup_main backup_site
  domain=$(sed -n 1p "$APP_DIR/.deploy-settings")
  https=$(sed -n 2p "$APP_DIR/.deploy-settings")
  if [ "$https" = 1 ]; then address="$domain"; else address="http://$domain"; fi
  site_file="$CADDY_DIR/sites.d/backend-dev-learning.caddy"
  main="$CADDY_DIR/Caddyfile"
  mkdir -p "$CADDY_DIR/sites.d"
  new=$(sed -e "s#__ADDRESS__#$address#g" -e "s#__APP_DIR__#$APP_DIR#g" "$APP_DIR/deploy/Caddyfile.site")

  backup_main=$(mktemp); backup_site=$(mktemp)
  [ -f "$main" ] && cp -p "$main" "$backup_main" || : > "$backup_main"
  [ -f "$site_file" ] && cp -p "$site_file" "$backup_site" || : > "$backup_site"

  if [ ! -f "$site_file" ] || [ "$(cat "$site_file")" != "$new" ]; then
    printf '%s\n' "$new" > "$site_file"; changed=1
  fi
  if [ ! -f "$main" ] || ! grep -qxF "$IMPORT_LINE" "$main"; then
    printf '\n# Extra sites (added by backend-dev-learning/deploy). Each file in sites.d is one site.\n%s\n' "$IMPORT_LINE" >> "$main"; changed=1
  fi

  if [ "$changed" = 1 ]; then
    if ! "$CADDY" validate --config "$main" --adapter caddyfile >/dev/null 2>&1; then
      cp -p "$backup_main" "$main"
      if [ -s "$backup_site" ]; then cp -p "$backup_site" "$site_file"; else rm -f "$site_file"; fi
      rm -f "$backup_main" "$backup_site"
      echo "The new Caddy config didn't validate, so the previous config was put back. Details:"
      "$CADDY" validate --config "$main" --adapter caddyfile 2>&1 | tail -5 || true
      return 1
    fi
    $SYSTEMCTL reload caddy 2>/dev/null || $SYSTEMCTL restart caddy
    echo "Caddy config updated and reloaded."
  fi
  rm -f "$backup_main" "$backup_site"
}

main() {
  if [ "$MODE" = --apply-config-only ]; then apply_config; exit; fi
  exec 9>"$LOCK"
  flock -w 120 9 || { echo "Another update is running."; exit 0; }
  if [ -d "$APP_DIR/.git" ]; then
    local before after
    before=$(git -C "$APP_DIR" rev-parse HEAD)
    if ! git -C "$APP_DIR" fetch -q --depth 1 origin "$BRANCH" 2>/dev/null; then
      log "Couldn't reach GitHub. Nothing changed."
    else
      after=$(git -C "$APP_DIR" rev-parse FETCH_HEAD)
      if [ "$before" != "$after" ]; then
        git -C "$APP_DIR" reset -q --hard "$after"
        chmod -R a+rX "$APP_DIR"
        echo "Updated ${before:0:7} -> ${after:0:7}: $(git -C "$APP_DIR" log -1 --format=%s)"
      else
        log "Already on the newest version (${after:0:7})."
      fi
    fi
  else
    log "$APP_DIR isn't a git checkout (installed from a package); re-run install.sh with a newer package to update."
  fi
  apply_config
}

# Everything runs from main(), so bash has read the whole script before git replaces this file.
main "$@"; exit
