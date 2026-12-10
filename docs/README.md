# Documentation

This repository is the generic **whitelabel recipe**. Start with the
[README quick start](../README.md), then use this index.

| If you want to… | Read |
|---|---|
| Configure envs and understand the root/per-service file model | [configuration.md](configuration.md) |
| Choose a deployment profile (optional panel, browser on-demand, lean) | [deployment-profiles.md](deployment-profiles.md) |
| Understand the services, ports, volumes, and trust boundaries | [architecture.md](architecture.md) |
| Deploy on a Docker-compatible host / Railway | [deploy.md](deploy.md) |
| Keep secrets out of the repo and off logs | [security.md](security.md) |
| Size the services and understand sleep/on-demand cost | [cost.md](cost.md) |
| Run the canonical local checks | [validation.md](validation.md) |
| Work on a branch and release safely | [branching.md](branching.md) |
| Use the zero-cost OpenCode-only CI | [opencode-ci.md](opencode-ci.md) |
| Understand the bridge/mobile surface and sales contract | [bridge-wrapper.md](bridge-wrapper.md) |
| Run one service in depth | [opencode/](../opencode/README.md), [browser/](../browser/README.md), [backup/](../backup/README.md), [bridge/](../bridge/README.md), [panel/](../panel/README.md) |
| Continue work from a previous operator | [handoff-template.md](handoff-template.md) |
| Contribute, report a vulnerability, or follow the code of conduct | [CONTRIBUTING.md](../CONTRIBUTING.md), [SECURITY.md](../SECURITY.md), [CODE_OF_CONDUCT.md](../CODE_OF_CONDUCT.md) |

## Canonical sources

- **Service contracts:** `docs/architecture.md`, `docs/deploy.md`.
- **Env model:** [configuration.md](configuration.md); names and placeholders:
  the root `.env.example` for shared must-match secrets, plus the per-service
  subsets (`opencode/`, `backup/`, `bridge/`, `panel/`, `browser/`) and
  `scripts/.env.example` for operator scripts. Never put real values in these
  files.
- **Checks:** `scripts/check.sh` and `docs/validation.md`.
- **Code:** when a translation or guide lags, the code and the env names win.

## Reference deployment vs recipe

The maintainer's reference deployment uses the same service contracts but may
run a different profile: the optional panel can be removed after the mobile
bridge reaches parity, the browser can run on-demand instead of always-on,
and the lean profile can be enabled. Those are deployment choices, not
architecture changes. Operator-specific modules, live state, and personal
data are not part of this repository.
