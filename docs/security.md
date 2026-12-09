# Segurança

## Princípios

- **Nunca commitar segredos.** Repo é receita; valores reais no Railway/GitHub secrets.
  `.env`/`.env.*` gitignored (exceto `.env.example`); placeholders `<...>`. Scan antes de commit.
- **Não copiar** `distributed-config`, repos com PEM/AWS keys, `PROJECTS.md`, handoffs
  de instância com dados pessoais, `service.json`, `rclone.conf`, `hosts.yml`, DBs, backups.
- **Sanitizar** e-mails pessoais, CPF, senhas, tokens reais, prefixos de token de cloud,
  chave PEM, `X-CDP-Token` com valor real, identificadores pessoais, domínios/IDs
  desnecessários. Domínios públicos podem ficar como exemplos, sem credenciais.
  `__CDP_TOKEN__` permanece placeholder.
- **Permissões** (runtime): `/root` 711; tokens 600; config 700; `/root/.opencode-backup-token`
  600; `service.json` removido; `.env` 600; `rclone.conf` 600. Não apagar
  `/root/.local/share/opencode`; não mover dados do servidor.
- **Não imprimir segredos** em logs/HTML/QR; `core.redact`; logs só tipo/status.
- **Não alterar produção** sem autorização; sem push automático; sem tocar `.git`/origins.

## Segredos (nomes; nunca valores no repo)

`RAILWAY_API_TOKEN`, `BACKUP_TOKEN`, `API_TOKEN`, `CDP_TOKEN`/`X-CDP-Token`, `PANEL_CPF`,
`PANEL_PASSWORD`, `PANEL_SECRET`, `BROWSER_PASSWORD`, `RCLONE_CONFIG_DRIVE_TOKEN`,
`RCLONE_CONFIG_DRIVE_CLIENT_ID`, `RCLONE_CONFIG_DRIVE_CLIENT_SECRET`, `REDIS_URL`,
`REDIS_PASSWORD`, `OPENCODE_TOKEN` (OAuth OpenCode), token `gh` do usuário, chaves SSH,
`*.pem`,`*.key`,`*.p12`,`*.pfx`, `service.json`, `rclone.conf`, `hosts.yml`,
`.opencode-backup-token`, AWS keys. Ver `.env.example`, `HANDOFF.md`, `AGENTS.md`.

## O que os serviços já fazem

- **backup.mjs**: exclui `.opencode-backup-token`,`service.json` do tar; token via env/file,
  nunca embalado; `.opencode-backup-token` lido para auth; não restaurar segredos cegamente.
- **workspace-backup.mjs**: redige `AKIA[0-9A-Z]{16}`, PEM, `gh[pousr]_…`, `xox…`; exclui
  `.env`, keys, `id_rsa/ed25519/ecdsa`, `*.pem/key/p12/pfx/jks`, `credentials`/`secrets`/`tokens`,
  `.opencode-backup-token`, `hosts.yml`; heavy excluídos; *state-only*; não copia `.git`.
- **backup-drive `core.redact`**: scrub `Authorization`,`Bearer`,`token|secret|password|api_key`,
  `AKIA…`, PEM, `gh…_`,`xox…`; redige valores de `BACKUP_TOKEN`,`API_TOKEN`,`REDIS_URL`,
  `RCLONE_CONFIG_DRIVE_*`,`AWS_*`; segredos só por env; sem `rclone.conf`; nunca loga env.
- **panel**: `BACKUP_TOKEN`/senha nunca no HTML/JS; backend; HMAC `compare_digest`; CSRF
  `X-Requested-With`; headers seguros; `Secure` cookie; QR só http/https.
- **browser + painel**: CDP `:9223` só rede privada; exige `X-CDP-Token` == `CDP_TOKEN`
  (o painel envia o mesmo valor); `__CDP_TOKEN__` placeholder renderizado em runtime; sem
  segredo no template; sem
  `X-CDP-Token` real. Chromium loopback `:9222`.
- **opencode-backup**: `Bearer ${BACKUP_TOKEN}`; `GET /health` público sem segredos;
  token não embalado em snapshots.
- **`__CDP_TOKEN__`**: literal placeholder em `browser/cdp-proxy.conf`; não substituir por
  valor real no repo; `CDP_TOKEN` env.

## Secret scan

Antes de commit (`gitleaks`/`trufflehog` ou `grep -rInE`). Padrões a checar:

```
# tokens reais: prefixos de cloud + corpo; ex. regex `AKIA[0-9A-Z]{16}`,
# `gho_`/`ghp_`/`ghs_`/`ghu_`/`glpat-` + corpo, `rlwy_` + corpo, `xox[baprs]-` + corpo,
# `gh[pousr]_[A-Za-z0-9_]{20,}`, `xox[baprs]-[A-Za-z0-9-]{10,}`
# chave PEM: `BEGIN\s+(RSA\s+|EC\s+|OPENSSH\s+)?PRIVATE KEY` ... `END ... PRIVATE KEY`
# `X-CDP-Token` seguido de `:`/`=`/espaço + valor real (placeholder __CDP_TOKEN__ ok)
# identificadores pessoais sensíveis; CPF heurística `\b[0-9]{11}\b`
[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}   # e-mails pessoais
(^|/)\.env$
(^|/)service\.json$
(^|/)rclone\.conf$
(^|/)hosts\.yml$
(^|/)\.opencode-backup-token$
```

CUIDADO: não commitar `PROJECTS.md`, handoffs de instância, `distributed-config`,
`*.pem`,`*.key`, `__pycache__`, `.venv`, `.pytest_cache`, `node_modules`, `*.db`, `*.log`,
`backups/`, `snapshots/`, `artifacts/`. Ver `.gitignore`.

## Rotação (P1; manual)

Rotacionar `BACKUP_TOKEN`, OAuth OpenCode, `CDP_TOKEN`, `PANEL_SECRET`, `PANEL_PASSWORD`,
senha Google/X, `RCLONE_CONFIG_DRIVE_*`, `API_TOKEN`, `REDIS_URL`, `gh`, SSH, AWS/EC2 de
`distributed-config` (não copiado). `service.json` regenerar; não commitar. Limpeza local
de segredos/logs; 600/700. MCPs duplicados restart controlado fora de atividade.

## Risco residual

- `__CDP_TOKEN__` é placeholder; segurança depende de `CDP_TOKEN` forte + rede privada.
- `BROWSER_PASSWORD` exibida ao usuário autenticado do painel (Selkies); nunca commitada.
- `RCLONE_CONFIG_DRIVE_TOKEN` JSON secreto; não imprimir; não commitar.
- O registry `/link` guarda o endereço durável do servidor; códigos de pareamento
  `/auth/connect/<code>` são one-time, expiram ~5min e não substituem o endereço.
  `?token=` no `/link?redirect=1` expõe `BACKUP_TOKEN` em query/logs; preferir header
  `Bearer`. Não commitar.
- `workspace-backup` redige padrões conhecidos mas não garante ausência de segredos em
  patches/untracked; revisar; não restaurar cegamente. `distributed-config` excluído.
- Sem `API_TOKEN`, `POST /api/tasks/...` → 503. Sem `BACKUP_TOKEN`, serviços não sobem.
