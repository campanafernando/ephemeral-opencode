FROM node:22-slim

# Router-only image minification is opt-in at build time (default OFF, so a
# plain build is byte-for-byte the previous behaviour). Build with
# --build-arg OPENCODE_ROUTER_ONLY=1 only after staging verification.
ARG OPENCODE_ROUTER_ONLY=0

RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates curl git tar gzip procps tini zsh python3 openssh-client \
 && rm -rf /var/lib/apt/lists/*

RUN npm install -g @opencode/cli@2.4.6 @railway/cli@5.79.0 @opencode/browse@0.3.1 \
 && if [ "$OPENCODE_ROUTER_ONLY" = "1" ]; then \
      rm -rf /usr/local/lib/node_modules/@opencode/cli/node_modules/@opencode/cli-* \
      && test -x /usr/local/lib/node_modules/@opencode/cli/bin/opencode.exe \
      && /usr/local/lib/node_modules/@opencode/cli/bin/opencode.exe --version \
      && npm cache clean --force \
      && rm -rf /root/.npm \
      && find /usr/local/lib/node_modules/@railway /usr/local/lib/node_modules/@opencode/browse -name '*.map' -delete; \
    fi

COPY boot.sh /usr/local/bin/opencode-boot
COPY opencode.default.json /etc/opencode/opencode.json
# Lean profile config (P1): shipped but unused unless OPENCODE_LEAN_PROFILE=1
# at runtime. The 3 GB memory guardrail is a host-dashboard cap, not a build
# or runtime setting of this image.
COPY opencode.lean.json /etc/opencode/opencode.lean.json
RUN chmod +x /usr/local/bin/opencode-boot

ENV NODE_ENV=production
STOPSIGNAL SIGTERM
ENTRYPOINT ["/usr/bin/tini","-g","-s","--","/usr/local/bin/opencode-boot"]
