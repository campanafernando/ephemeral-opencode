# ephemeral-opencode

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

A host-portable recipe for a persistent remote OpenCode instance: state on one
volume, a thin bridge over Postgres for Telegram bots, state-only backups, an
on-demand Selkies browser, and an optional mobile panel.

![ephemeral-opencode in a terminal: copy the env templates, services come online on persistent volumes over private networking, then open the optional panel or the bridge mobile surface and pair your phone](docs/assets/ephemeral-terminal.svg)

## What is this?

This repository is the **generic, MIT-licensed recipe**, not a hosted service.
It defines the service contracts, ports, volumes, and env names; run it on any
Docker-compatible host. Operator-specific modules, site content, accounts, and
live state stay in the maintainer's private workspace, never here.

A reference deployment may run a different **profile** (optional panel removed,
browser on-demand, lean `opencode`) without changing the contracts. See
[deployment profiles](docs/deployment-profiles.md).

## Services

| Service | Role | Required? | Guide |
|---|---|---|---|
| `opencode` | OpenCode server + MCPs + backup/link helpers | yes | [opencode/README.md](opencode/README.md) |
| `bridge` | Thin FastAPI over Postgres: bots, sessions, sales, mobile surface | yes | [bridge/README.md](bridge/README.md) |
| Postgres | Durable store for the bridge (bots, sessions, offsets, sales) | yes | [docs/deploy.md](docs/deploy.md) |
| `opencode-backup` | Snapshots, link registry, artifacts, workspace state | yes | [backup/README.md](backup/README.md) |
| `browser` | Selkies L0 Chromium + private CDP proxy | on demand | [browser/README.md](browser/README.md) |
| `opencode-panel` | Login, pairing link/QR, status, browser card | optional | [panel/README.md](panel/README.md) |
| Telegram pollers | One `python -m app.poller` process per bot token | at cutover | [bridge/README.md](bridge/README.md) |

The bridge API never starts a poller. Never run two pollers for the same token.

## Quick start

There is no compose file or one-click installer: each host maps the build
contexts, volumes, and envs itself. The full contract is
[docs/deploy.md](docs/deploy.md).

1. Provision a managed Postgres and the persistent volumes; apply
   `bridge/schema.sql` and seed a `front`/`bot` row (step 0 in
   [docs/deploy.md](docs/deploy.md)).
2. Deploy in dependency order: `opencode-backup` → `opencode` → `bridge` →
   optional `opencode-panel` → optional `browser`.
3. Set the shared values from the root `.env.example` and each service's
   example (`opencode/`, `backup/`, `bridge/`, `panel/`, `browser/`; scripts in
   `scripts/.env.example`). Copy to `.env` locally only; never commit it.
4. Verify the bridge against the seeded database (`/ready` alone is not proof),
   then run `bash scripts/check.sh` locally.
5. Pair a phone through the optional panel or `opencode pair`; the durable
   address is the server link, not a one-time code.

## Documentation

| If you want to… | Read |
|---|---|
| Find the right doc | [docs/README.md](docs/README.md) |
| Configure envs and understand root vs per-service files | [docs/configuration.md](docs/configuration.md) |
| Choose a profile (optional panel, browser on-demand, lean) | [docs/deployment-profiles.md](docs/deployment-profiles.md) |
| Understand services, ports, volumes, trust boundaries | [docs/architecture.md](docs/architecture.md) |
| Deploy on a Docker-compatible host / Railway | [docs/deploy.md](docs/deploy.md) |
| Keep secrets out of the repo and off logs | [docs/security.md](docs/security.md) |
| Size services and understand sleep/on-demand cost | [docs/cost.md](docs/cost.md) |
| Run the canonical checks | [docs/validation.md](docs/validation.md) |
| Work on a branch / use the zero-cost CI | [docs/branching.md](docs/branching.md), [docs/opencode-ci.md](docs/opencode-ci.md) |
| Understand the bridge/mobile and sales contract | [docs/bridge-wrapper.md](docs/bridge-wrapper.md) |

## Deployment profiles

The default is the 6-service recipe above (panel optional, browser Selkies L0).
The maintainer's reference profile removes the panel after mobile-bridge
parity, runs the browser on-demand, and enables the lean P1 profile. Those are
profile choices; ports, volumes, env names, and service boundaries stay stable.
See [docs/deployment-profiles.md](docs/deployment-profiles.md) and
[opencode/README.md](opencode/README.md).

## Support

- Usage questions and bugs: GitHub Issues/Discussions on this repository.
- Security reports: follow [SECURITY.md](SECURITY.md); do not open a public
  issue for a suspected vulnerability or secret leak.
- No personal contact or operator data is part of this repository.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md) for setup, the canonical check
(`bash scripts/check.sh`), and pull-request rules. Community expectations are in
[CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md); notable changes are in
[CHANGELOG.md](CHANGELOG.md).

## License

MIT — see [LICENSE](LICENSE).
