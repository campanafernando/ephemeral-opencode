# Contributing

1. Work on a branch/worktree; one agent/owner per file at a time.
2. Never commit secrets, tokens, personal ids, e-mails, live hostnames,
   absolute operator paths, or business/personal vault material. Use
   placeholders in `.env.example` and generic defaults in code (`BOT_NAME`,
   `BOT_FRONT`, `BOT_PERSONA_FILE`, ...); legacy env aliases stay working.
3. Validate before pushing:
   - `python3 -m compileall panel backup-drive gateway telegram-bot`
   - `python3 -m pytest backup-drive gateway/tests telegram-bot/tests -q`
   - secret scan (gitleaks/trufflehog) + grep for brand/hostname/path leaks
4. Do not deploy, rewrite history, or publish a scrubbed tree without an
   explicit maintainer decision.
5. Keep changes minimal and behavior-preserving; env overrides are the
   compatibility path for branded deployments.
