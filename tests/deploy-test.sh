#!/usr/bin/env bash
# End-to-end test of deploy/install.sh and deploy/update.sh in a sandbox: a bare git repo stands in for GitHub,
# stub caddy/systemctl record what would happen, and a fake Meme Radar Caddyfile checks we never break it.
#   bash tests/deploy-test.sh
set -euo pipefail
REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
T="$(mktemp -d)"
HTTP_PID=""
trap 'kill $HTTP_PID 2>/dev/null || true; rm -rf "$T"' EXIT
export HOME="$T/home"; mkdir -p "$HOME" "$T/bin" "$T/caddy" "$T/units"
pass=0
ok() { pass=$((pass + 1)); printf '  ok  %s\n' "$*"; }
fail() { printf '  FAIL %s\n' "$*"; exit 1; }

# --- stubs
cat > "$T/bin/caddy" <<'EOF'
#!/usr/bin/env bash
# validate --config FILE --adapter caddyfile : check imports exist, braces balance, no placeholders, no BROKEN marker
[ "$1" = validate ] || exit 0
main="$3"; files=("$main")
while read -r _ glob; do for f in $glob; do [ -f "$f" ] && files+=("$f"); done; done < <(grep '^import ' "$main")
for f in "${files[@]}"; do
  grep -q 'BROKEN\|__ADDRESS__\|__APP_DIR__' "$f" && { echo "invalid: $f"; exit 1; }
  o=$(tr -cd '{' < "$f" | wc -c); c=$(tr -cd '}' < "$f" | wc -c)
  [ "$o" = "$c" ] || { echo "unbalanced braces: $f"; exit 1; }
done
exit 0
EOF
cat > "$T/bin/systemctl" <<EOF
#!/usr/bin/env bash
echo "\$*" >> "$T/systemctl.log"
EOF
chmod +x "$T/bin/"*

# --- fake GitHub: bare repo from the current working tree
mkdir -p "$T/src"
tar -C "$REPO_ROOT" --exclude ./.git --exclude ./site/videos --exclude ./dist -cf - . | tar -C "$T/src" -xf -
git -C "$T/src" init -q -b main && git -C "$T/src" -c user.email=t@t -c user.name=t add -A && git -C "$T/src" -c user.email=t@t -c user.name=t commit -qm "initial"
git clone -q --bare "$T/src" "$T/origin.git"

# --- Meme Radar's existing Caddyfile
cat > "$T/caddy/Caddyfile" <<'EOF'
http://gg.ortecplus.com {
	reverse_proxy 127.0.0.1:3000
}
EOF
cp "$T/caddy/Caddyfile" "$T/meme.orig"

# --- a local web server standing in for Caddy, serving the installed site
APP="$T/opt/backend-dev-learning"
mkdir -p "$APP/site"
PORT=$((20000 + RANDOM % 20000))
(cd "$T" && python3 -m http.server "$PORT" --directory "$APP/site" >/dev/null 2>&1) & HTTP_PID=$!

export BD_APP_DIR="$APP" BD_CADDY_DIR="$T/caddy" BD_UNIT_DIR="$T/units" BD_SYSTEMCTL="$T/bin/systemctl" \
  BD_CADDY="$T/bin/caddy" BD_REPO="$T/origin.git" BD_SKIP_PACKAGES=1 BD_LOCK="$T/lock" BD_HEALTH_URL="http://127.0.0.1:$PORT/"
rmdir "$APP/site"; rmdir "$APP"   # install expects an empty or missing target

echo "1. First install"
out=$(bash "$REPO_ROOT/deploy/install.sh" backend.ortecplus.com 2>&1) || { echo "$out"; fail "install failed"; }
[ -f "$APP/site/index.html" ] && ok "site files installed" || fail "no site files"
grep -q '^http://backend.ortecplus.com {' "$T/caddy/sites.d/backend-dev-learning.caddy" && ok "site block for http://backend.ortecplus.com" || fail "site block address"
grep -q "root \* $APP/site" "$T/caddy/sites.d/backend-dev-learning.caddy" && ok "site block root points at the checkout" || fail "root path"
grep -q 'reverse_proxy 127.0.0.1:3000' "$T/caddy/Caddyfile" && ok "Meme Radar block untouched" || fail "meme block lost"
[ "$(grep -c "^import $T/caddy/sites.d/\*.caddy$" "$T/caddy/Caddyfile")" = 1 ] && ok "import line added once" || fail "import line"
grep -q 'reload caddy' "$T/systemctl.log" && ok "caddy reloaded" || fail "no reload"
grep -q 'enable --now backend-dev-learning-update.timer' "$T/systemctl.log" && [ -f "$T/units/backend-dev-learning-update.timer" ] && ok "auto-deploy timer installed" || fail "timer"
echo "$out" | grep -q 'Done. Open http://backend.ortecplus.com' && ok "health check passed" || { echo "$out"; fail "health check"; }

echo "2. Second install is idempotent"
: > "$T/systemctl.log"
bash "$REPO_ROOT/deploy/install.sh" backend.ortecplus.com >/dev/null 2>&1 || fail "re-install failed"
[ "$(grep -c '^import ' "$T/caddy/Caddyfile")" = 1 ] && ok "still one import line" || fail "duplicate import"
grep -q 'reload caddy' "$T/systemctl.log" && fail "reloaded caddy with no change" || ok "no needless caddy reload"

echo "3. Meme Radar's installer rewrites the Caddyfile; update.sh repairs the import"
cp "$T/meme.orig" "$T/caddy/Caddyfile"
bash "$REPO_ROOT/deploy/update.sh" --quiet >/dev/null 2>&1 || fail "update failed"
[ "$(grep -c '^import ' "$T/caddy/Caddyfile")" = 1 ] && ok "import line restored" || fail "import not restored"

echo "4. A new commit goes live"
sed -i 's/Seven Days to Python Backend on AWS<\/title>/Seven Days to Python Backend on AWS (v2)<\/title>/' "$T/src/site/index.html"
git -C "$T/src" -c user.email=t@t -c user.name=t commit -qam "Update title" && git -C "$T/src" push -q "$T/origin.git" main
out=$(bash "$REPO_ROOT/deploy/update.sh" --quiet 2>&1) || fail "update failed: $out"
echo "$out" | grep -q 'Updated .* Update title' && ok "update reported the new commit" || fail "no update message: $out"
grep -q '(v2)' "$APP/site/index.html" && ok "new content is served" || fail "content not updated"
out=$(bash "$REPO_ROOT/deploy/update.sh" --quiet 2>&1) && [ -z "$out" ] && ok "quiet when nothing changed" || fail "noisy no-op: $out"

echo "5. A broken Caddy template is rejected and the old config kept"
cp "$T/caddy/sites.d/backend-dev-learning.caddy" "$T/site.before"; cp "$T/caddy/Caddyfile" "$T/main.before"
printf 'BROKEN\n' >> "$T/src/deploy/Caddyfile.site"
git -C "$T/src" -c user.email=t@t -c user.name=t commit -qam "Break config" && git -C "$T/src" push -q "$T/origin.git" main
: > "$T/systemctl.log"
if out=$(bash "$REPO_ROOT/deploy/update.sh" 2>&1); then fail "broken config accepted"; fi
echo "$out" | grep -q "didn't validate" && ok "validation failure reported" || fail "no validation message: $out"
cmp -s "$T/site.before" "$T/caddy/sites.d/backend-dev-learning.caddy" && cmp -s "$T/main.before" "$T/caddy/Caddyfile" && ok "previous config restored" || fail "config not restored"
grep -q 'reload caddy' "$T/systemctl.log" && fail "reloaded a broken config" || ok "caddy not reloaded"
git -C "$T/src" -c user.email=t@t -c user.name=t revert --no-edit HEAD >/dev/null && git -C "$T/src" push -q "$T/origin.git" main
bash "$REPO_ROOT/deploy/update.sh" --quiet >/dev/null 2>&1 && ok "fix commit deploys again" || fail "recovery failed"

echo "6. HTTPS option"
BD_HTTPS=1 bash "$REPO_ROOT/deploy/install.sh" backend.ortecplus.com >/dev/null 2>&1 || fail "https install failed"
grep -q '^backend.ortecplus.com {' "$T/caddy/sites.d/backend-dev-learning.caddy" && ok "https site address" || fail "https address"
bash "$REPO_ROOT/deploy/update.sh" --quiet >/dev/null 2>&1
grep -q '^backend.ortecplus.com {' "$T/caddy/sites.d/backend-dev-learning.caddy" && ok "https setting survives updates" || fail "https lost on update"

echo "7. Package install (no GitHub)"
PKG="$T/pkg"; mkdir -p "$PKG"
bash "$REPO_ROOT/tools/package.sh" "$PKG" >/dev/null 2>&1 || fail "package build failed"
tar xzf "$PKG"/backend-dev-learning-deploy-*.tar.gz -C "$PKG"
: > "$T/systemctl.log"
APP2="$T/opt2/backend-dev-learning"
kill $HTTP_PID 2>/dev/null || true
mkdir -p "$APP2/site"; (cd "$T" && python3 -m http.server "$PORT" --directory "$APP2/site" >/dev/null 2>&1) & HTTP_PID=$!
rmdir "$APP2/site"
out=$(BD_APP_DIR="$APP2" bash "$PKG/backend-dev-learning/deploy/install.sh" backend.ortecplus.com 2>&1) || { echo "$out"; fail "package install failed"; }
[ -f "$APP2/site/index.html" ] && [ ! -d "$APP2/.git" ] && ok "package copied without git" || fail "package copy"
grep -q 'enable --now' "$T/systemctl.log" && fail "auto-deploy enabled for a package install" || ok "no auto-deploy for package installs"

echo "All $pass checks passed."
