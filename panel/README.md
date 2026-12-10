# Painel OpenCode

Painel web mínimo (FastAPI + Uvicorn, HTML inline) para:

- ver o link de conexão vigente;
- gerar um novo link no helper e registrá-lo no serviço de backup;
- copiar o link / abrir / escanear o QR code;
- acompanhar o status do serviço de backup (snapshots e último snapshot).

Mobile-first, sem dependências de front-end, sem Jinja. Todo acesso ao helper e
ao backup acontece **no servidor**; `BACKUP_TOKEN` nunca aparece no HTML/JS.

## Variáveis de ambiente

Nomes/placeholders em [`.env.example`](.env.example) (subset; segredos
compartilhados no arquivo raiz). Valores reais ficam no secret store do host.

| Variável | Obrigatória | Default | Descrição |
|---|---|---|---|
| `PANEL_CPF` | sim | — | CPF aceito no login (com ou sem pontuação). |
| `PANEL_PASSWORD` | sim | — | Senha do painel. |
| `PANEL_SECRET` | sim | — | Segredo HMAC da sessão. Gere com `openssl rand -hex 32`. |
| `BACKUP_TOKEN` | sim | — | Bearer token usado nas chamadas ao backup e ao helper. |
| `BACKUP_URL` | não | `http://opencode-backup:8080` | Base do serviço de backup (nome bare de serviço Docker). |
| `HELPER_URL` | não | `http://opencode:8787` | Primeira tentativa do helper de links. |
| `HELPER_PUBLIC_URL` | não | vazio | Fallback do helper (ex.: URL pública) se `HELPER_URL` falhar. |
| `SALES_API_URL` | não | `http://bridge:8080` (código) | Proxy do resumo de sales (bridge). No perfil de referência, apontar explicitamente para a URL privada do bridge. |
| `SALES_API_TOKEN` | não | fallback `BACKUP_TOKEN` | Bearer enviado ao `SALES_API_URL` (só servidor). No bridge, vale também `PANEL_SALES_TOKEN`. |
| `SALES_DB_PATH` | não | `/data/sales.db` | SQLite local lido quando o arquivo existe; sem arquivo, o painel usa o proxy acima e retorna zeros se ele falhar. |
| `PANEL_TRUST_X_FORWARDED_FOR` | não | desligado | Só `=1` confia em `X-Forwarded-For` (IP do limiter de login). Usar apenas atrás de proxy conhecido (ex.: edge do Railway); default é o IP do socket. |
| `BROWSER_CDP_URL` | não | `http://browser:9223` | CDP privado usado só para consultar `/json/version`. |
| `CDP_TOKEN` / `BROWSER_CDP_TOKEN` | sim para o card Browser | — | Deve ser idêntico ao `CDP_TOKEN` do serviço `browser`; enviado como `X-CDP-Token`. `CDP_TOKEN` tem precedência; `BROWSER_CDP_TOKEN` é o nome de produção. |
| `BROWSER_PUBLIC_URL` | não | `https://browser.example.com` | Selkies público aberto pelo card Browser. |
| `BROWSER_USER` | não | `opencode` | Usuário exibido nas instruções de acesso. |
| `BROWSER_PASSWORD` | não | vazio | Lida só no servidor e **nunca renderizada**: o card mostra apenas "configurada no Railway (não exibida)". Recuperar o valor pelo console do Railway. |
| `PORT` | não | `8080` | Usada apenas ao rodar `python app.py`; o Dockerfile fixa 8080. |

O app sobe mesmo sem configuração, mas o login responde 503 até
`PANEL_CPF`, `PANEL_PASSWORD` e `PANEL_SECRET` existirem. Sem `BACKUP_TOKEN` as
rotas de dados falham com 502 (o token não tem default inseguro).

## Rodando localmente

```sh
cd panel
python -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt

export PANEL_CPF=<CPF>
export PANEL_PASSWORD='<PANEL_PASSWORD>'
export PANEL_SECRET="$(openssl rand -hex 32)"
export BACKUP_TOKEN='<BACKUP_TOKEN>'
export BACKUP_URL='http://127.0.0.1:8080'
export HELPER_URL='http://127.0.0.1:8787'
# export HELPER_PUBLIC_URL='https://helper.example.com'

uvicorn app:app --host 127.0.0.1 --port 8099
```

Abra `http://127.0.0.1:8099`. O cookie de sessão é `Secure` (exigido em
produção, onde o Railway termina TLS). Em HTTP local, navegadores não reenviam
esse cookie; para testar via linha de comando, capture o `Set-Cookie` do login e
mande o header `Cookie` manualmente. Não há opção para desativar `Secure`.

## Docker

```sh
docker build -t opencode-panel panel
docker run --rm -p 8099:8080 \
  -e PANEL_CPF=<CPF> \
  -e PANEL_PASSWORD='<PANEL_PASSWORD>' \
  -e PANEL_SECRET="$(openssl rand -hex 32)" \
  -e BACKUP_TOKEN='<BACKUP_TOKEN>' \
  opencode-panel
```

## Deploy sugerido (NÃO executado)

Crie/aponte um serviço **novo** para o painel (não use o serviço `opencode`):

```sh
cd panel

# 1) Selecione o projeto/serviço do painel no Railway CLI.
#    Use o nome do serviço novo, por exemplo "opencode-panel".
railway link

# 2) Configure as variáveis no serviço do painel.
railway variables --service opencode-panel \
  --set PANEL_CPF='...' \
  --set PANEL_PASSWORD='...' \
  --set PANEL_SECRET="$(openssl rand -hex 32)" \
  --set BACKUP_TOKEN='...' \
  --set BACKUP_URL='http://opencode-backup:8080' \
  --set HELPER_URL='http://opencode:8787' \
  --set SALES_API_URL='http://bridge:8080' \
  --set SALES_API_TOKEN='...'

# 3) Deploy do diretório atual (Dockerfile na raiz).
railway up --service opencode-panel
```

O painel escuta em `0.0.0.0:8080`, pronto para o proxy do Railway. Não é
necessário volume.

## Rotas

| Método | Rota | Auth | Função |
|---|---|---|---|
| GET | `/login` | pública | Formulário de login. |
| POST | `/login` | pública | Valida CPF/senha e grava cookie assinado (7 dias). |
| GET | `/logout` | cookie | Apaga o cookie e volta ao login. |
| GET | `/` | cookie | Dashboard. |
| GET | `/api/current` | cookie | `GET {BACKUP_URL}/link` com Bearer; expõe o endereço durável (deriva a base se o registry tiver código legado). |
| POST | `/api/new-link` | cookie + `X-Requested-With: panel` | Emite código de pareamento one-time (5 min) no helper e devolve URL + `expires_at` + QR; **não** grava o código no registry. |
| GET | `/api/status` | cookie | `GET {BACKUP_URL}/health` (público no backup). |
| GET | `/api/browser` | cookie | `GET {BROWSER_CDP_URL}/json/version` com timeout curto; falha retorna 200 com `ok:false`. |
| GET | `/api/sales/summary` | cookie | Resumo de sales sem PII: lê `SALES_DB_PATH` quando existe; senão proxy `GET {SALES_API_URL}/api/sales/summary` com Bearer. Sem DB/proxy retorna zeros (200). |
| GET | `/api/qr?url=...` | cookie | PNG do QR (somente `http/https`, até 2048 chars). |

### Sessão

Cookie `panel_session` = `base64url(payload).base64url(HMAC-SHA256)`, onde
`payload = CPF|issued|nonce` (formato atual; nonce novo a cada login).
Tokens legados de 2 partes `CPF|issued` (pré-hardening) ainda são aceitos até
expirarem. O logout revoga o nonce em memória — um restart esquece as
revogações, então rotacionar `PANEL_SECRET` é o que invalida todas as sessões.
Flags: `HttpOnly`, `SameSite=Lax`, `Secure`, `Max-Age=604800` (7 dias). A
assinatura e o CPF são comparados com `hmac.compare_digest`; timestamps no
futuro (>5 min) ou expirados são rejeitados.

### Contrato assumido com os serviços

- `GET {BACKUP_URL}/link` → JSON com `url`, `kind`, `one_time`, `created_at`,
  `expires_at`, `updated_at` (aceita string legada e normaliza). O painel usa
  `url` como endereço durável e nunca exibe um código one-time como link atual.
- `POST {HELPER_URL}/new-link` (Bearer) → JSON com `url`, `code`, `base_url`,
  `expires_in` (~300), `expires_at`, `created_at`, `one_time: true`. Se a resposta
  não tiver URL, o app tenta `HELPER_PUBLIC_URL` como fallback.
- `POST {BACKUP_URL}/link` (Bearer) → usado pelo `backup.mjs`/boot para publicar
  o endereço base (`kind: "server"`, `one_time: false`). O painel **não** grava
  códigos de pareamento no registry.
- `GET {BACKUP_URL}/health` → JSON livre. São procurados `status`/`ok` e
  contagens em `snapshots`, `snapshot_count`, `count`, `total_snapshots`; o
  último snapshot em `last_snapshot`, `latest_snapshot`, `last_snapshot_at`,
  `last_backup`, etc.

- `GET {SALES_API_URL}/api/sales/summary` (Bearer `SALES_API_TOKEN`, com fallback
  para `BACKUP_TOKEN`) → agregado de sales sem PII, usado quando `SALES_DB_PATH`
  não existe localmente. No default 6 esse serviço é o `bridge`, que também aceita
  `PANEL_SALES_TOKEN` como Bearer.

Backup e helper usam `BACKUP_TOKEN` como Bearer; o resumo de sales usa
`SALES_API_TOKEN` (fallback `BACKUP_TOKEN`).

## Segurança

- Token e senha nunca são renderizados no HTML/JS; chamadas externas só no backend.
  `BROWSER_PASSWORD` idem: nunca exibida — o card diz apenas que está configurada.
- `POST /api/new-link` exige o header `X-Requested-With: panel` (defesa CSRF
  complementar ao `SameSite=Lax`).
- Headers: CSP restritiva (self + inline necessário), `X-Content-Type-Options`,
  `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, `Permissions-Policy`,
  `Strict-Transport-Security`, `Cache-Control: no-store`.
- Logs registram apenas tipo de erro / status HTTP; nunca senha, cookie ou token.
- QR aceita apenas URLs `http/https` e é gerado server-side com
  `qrcode[pil]`.

## Teste rápido (com mock local dos serviços)

Com o app rodando em `127.0.0.1:8099`:

```sh
# login (guarde o Set-Cookie manualmente; o cookie é Secure)
curl -i -X POST http://127.0.0.1:8099/login \
  -d 'cpf=<CPF>' -d 'password=<PANEL_PASSWORD>'

# com o cookie capturado:
curl -H 'Cookie: panel_session=...' http://127.0.0.1:8099/api/status
curl -H 'Cookie: panel_session=...' -H 'X-Requested-With: panel' \
  -X POST http://127.0.0.1:8099/api/new-link
```
