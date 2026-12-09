# AGENTS.md — ephemeral-opencode

Este repositório é a receita replicável do setup OpenCode remoto.

## Regras

- Nunca commitar segredos, tokens, PEM, AWS keys, CPF, senhas ou e-mails pessoais.
- Usar `.env.example` com placeholders; valores reais ficam no Railway/GitHub.
- Não copiar o repositório `distributed-config` nem seus segredos.
- Não alterar `/root/.local/share/opencode` (dados do servidor) ao trabalhar neste repo.
- Subagents devem escrever handoffs em `/tmp` e não fazer deploy sem autorização.
- Subagents que editam código devem usar worktree próprio ou ownership explícito
  por arquivo; nunca dois agentes no mesmo arquivo ao mesmo tempo.
- Antes de commit: rodar secret scan e revisar `git diff --cached`.
- O workspace de desenvolvimento real é `<workspace-root>`; este repo é a receita.

## Layout esperado

```
opencode/       Dockerfile, boot.sh, config default
panel/          FastAPI app, requirements, Dockerfile
browser/        Dockerfile, cdp-proxy template, s6 service
backup/         Node server.js, package.json
backup-drive/   FastAPI + Celery + rclone
bridge/         Thin FastAPI/Postgres API + Telegram poller (app.poller)
scripts/        backup/restore/workspace/watchdog/link-helper
docs/           arquitetura, deploy, segurança, custo
```

## Como validar

- `bash scripts/check.sh` — bloco canônico do default (panel + bridge);
  ver `docs/validation.md`. CI roda o mesmo script.
- Legado (`backup-drive`, `gateway`, `telegram-bot`, `session-bridge`):
  suites próprias quando esse perfil for usado.
- Secret scan: `gitleaks`, `trufflehog` ou grep pelos padrões conhecidos.
- Não iniciar serviços de produção durante testes.
