#!/bin/bash
# Cloudflare quick tunnel (no account / domain) to the Numenor console on 127.0.0.1:8020.
# The trycloudflare.com URL changes every time cloudflared starts (reboot, crash, restart), so it is
# written to data/tunnel_url; the app uses it as its public address (Telegram "Open" button) and
# phonewatch-ds is restarted when it changed. Run by numenor-tunnel.service.
D=${PW_DIR:-/media/egox/42/PHONEWATCH_DS}
F=$D/data/tunnel_url
cloudflared tunnel --no-autoupdate --url http://127.0.0.1:8020 2>&1 | while IFS= read -r line; do
  echo "$line"
  u=$(grep -oE 'https://[a-z0-9-]+\.trycloudflare\.com' <<<"$line" | head -1)
  if [ -n "$u" ] && [ "$u" != "$(cat "$F" 2>/dev/null)" ]; then
    echo "$u" > "$F.tmp" && mv "$F.tmp" "$F"
    echo "published $u"
    docker restart phonewatch-ds >/dev/null && echo "phonewatch-ds restarted for the new URL"
  fi
done
