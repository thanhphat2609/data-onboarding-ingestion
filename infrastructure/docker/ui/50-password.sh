#!/bin/sh
# Asks for a user name and password (HTTP basic auth) on every page and API call when UI_PASSWORD is set; without it the
# Web UI is open to anyone who can reach it. Runs on every start, so a changed or removed password takes effect.
set -eu

conf=/etc/nginx/ui-password.conf
users=/etc/nginx/ui-users
rm -f "$conf" "$users"

if [ -z "${UI_PASSWORD:-}" ]; then
  echo "UI_PASSWORD is not set: the Web UI has no login"
  exit 0
fi

hash=$(printf '%s\n' "$UI_PASSWORD" | mkpasswd -P 0 -m sha512)
printf '%s:%s\n' "${UI_USER:-admin}" "$hash" > "$users"
chown root:nginx "$users"
chmod 640 "$users"
printf 'auth_basic "Data Onboarding";\nauth_basic_user_file %s;\n' "$users" > "$conf"
