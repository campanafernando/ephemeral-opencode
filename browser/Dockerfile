# Pin: lscr.io/linuxserver/chromium 227704bc-ls67 (2026-12-05); digest of multi-arch index.
# Bump manually: docker buildx imagetools inspect lscr.io/linuxserver/chromium:latest
ARG CHROMIUM_IMAGE=lscr.io/linuxserver/chromium@sha256:669d4cd25ce58f2b06be2fb6db9b2443d338e34f753ef7280b520bd6139727be
FROM ${CHROMIUM_IMAGE}

# The upstream image no longer ships nginx; install it before the CDP proxy.
RUN if command -v apk >/dev/null 2>&1; then \
      apk add --no-cache nginx; \
    elif command -v apt-get >/dev/null 2>&1; then \
      apt-get update && apt-get install -y --no-install-recommends nginx && rm -rf /var/lib/apt/lists/*; \
    else \
      echo "no supported package manager for nginx" >&2; exit 1; \
    fi

# OpenCode Browse extension, built from the same pinned version as the relay.
# The manifest carries a fixed key, so the extension id is stable:
# afeafocngkodbmaipcngoamamfmekgfo
COPY browse-extension /browse-extension

COPY cdp-proxy.conf /etc/nginx/cdp-proxy.conf
COPY svc-cdp-proxy-run /etc/s6-overlay/s6-rc.d/svc-cdp-proxy/run

RUN chmod +x /etc/s6-overlay/s6-rc.d/svc-cdp-proxy/run \
 && printf 'longrun\n' > /etc/s6-overlay/s6-rc.d/svc-cdp-proxy/type \
 && mkdir -p /etc/s6-overlay/s6-rc.d/user/contents.d \
 && touch /etc/s6-overlay/s6-rc.d/user/contents.d/svc-cdp-proxy
