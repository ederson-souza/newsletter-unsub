# Suporte multi-provedor (Gmail) + preparo para GitHub — Design

Data: 2026-06-26

## Contexto e objetivo

A ferramenta hoje escaneia iCloud e Outlook em busca de newsletters (cabeçalho
`List-Unsubscribe`) e descadastra em lote, rodando 100% local. Dois objetivos:

1. **Suportar Gmail** (além de Apple e Outlook), cobrindo a maioria dos usuários.
2. **Preparar o repositório para publicação no GitHub** (pedido recorrente após
   divulgação no LinkedIn).

Decisões já tomadas com o usuário:

- Gmail conecta via **senha de app por IMAP** (igual ao iCloud; exige 2FA na
  conta Google). OAuth2 foi descartado por exigir registro no Google Cloud e
  verificação de escopo restrito — fricção alta para uso local.
- Arquitetura: **extrair um núcleo IMAP compartilhado** (Opção A). iCloud e
  Gmail viram config; `mail_icloud.py` é **removido**.
- UI: **um provedor por vez**. Um seletor de provedor substitui os dois cards
  fixos; conecta uma conta ativa e escaneia só ela.
- Outlook permanece com o **client ID público multi-tenant do "Outlook Desktop"**
  (`d3590ed6-52b3-4102-aeff-aad2292ab01c`) — **sem necessidade de Azure**. Azure
  segue como caminho opcional documentado.

## Arquitetura

### Núcleo IMAP compartilhado — `mail_imap.py` (novo)

Concentra toda a lógica hoje duplicada entre `mail_icloud.py` e `mail_outlook.py`:

- `decode_mime_words(s: str) -> str`
- `scan_inbox(imap_conn, limit: int, deep: bool) -> List[Dict]` — recebe uma
  conexão IMAP **já aberta e autenticada** e faz a varredura: lê
  `BODY.PEEK[HEADER]` das mensagens mais recentes, extrai `List-Unsubscribe` /
  `List-Unsubscribe-Post`, agrupa por remetente e, com `deep`, faz fallback no
  corpo HTML quando não há link no cabeçalho. Não conhece provedor.
- `connect_basic(host, port, email, password) -> IMAP4_SSL` — login básico
  (senha de app) para iCloud/Gmail.
- `send_mailto_basic(smtp_host, smtp_port, email, password, mailto_url) -> None`
  — envio SMTP via STARTTLS + login básico.

A varredura devolve, por mensagem, o mesmo formato de hoje (`sender_name`,
`sender_email`, `subject`, `date`, `list_unsubscribe`, `list_unsubscribe_post`).
O `provider` é anexado pelo chamador (`main.py`).

### Registro de provedores — em `main.py`

Dicionário declarativo. Adicionar Yahoo ou "IMAP genérico" no futuro = ~5 linhas.

```python
PROVIDERS = {
  "icloud":  {"label": "Apple/iCloud", "imap": ("imap.mail.me.com", 993),
              "smtp": ("smtp.mail.me.com", 587), "auth": "basic"},
  "gmail":   {"label": "Gmail",        "imap": ("imap.gmail.com", 993),
              "smtp": ("smtp.gmail.com", 587),   "auth": "basic"},
  "outlook": {"label": "Outlook",      "imap": ("outlook.office365.com", 993),
              "smtp": ("smtp.office365.com", 587), "auth": "oauth"},
}
```

### `mail_outlook.py` — encolhe

Mantém apenas o que é específico de OAuth: `OutlookSession` (device flow,
refresh de token), `connect()` (IMAP via XOAUTH2) e `send_mailto_unsubscribe()`
(SMTP via XOAUTH2). A varredura passa a delegar para `mail_imap.scan_inbox`,
passando a conexão XOAUTH2 já aberta. **O fluxo de autenticação não muda** — o
usuário continua sem precisar de Azure.

### `mail_icloud.py` — removido

Toda a sua lógica está coberta pelo núcleo basic + config do registro.

## Sessão de conta única + API

`SESSION` deixa de ser multi-conta:

```python
SESSION = {
  "provider": None,        # "icloud" | "gmail" | "outlook"
  "email": None,
  "app_password": None,    # só para provedores basic
  "newsletters": {},       # key -> dict (resultado da última varredura)
}
```

Endpoints:

- `POST /api/connect` — body `{provider, email, app_password}` para provedores
  `auth: "basic"`. Valida o login IMAP (`connect_basic` + logout) e grava a conta
  ativa. Retorna `400` em falha de conexão.
- `POST /api/outlook/device-start` e `GET /api/outlook/device-status` —
  mantidos (fluxo assíncrono). No sucesso, gravam a conta ativa no `SESSION`
  (`provider="outlook"`, `email` do token).
- `POST /api/disconnect` — limpa a conta ativa (incluindo reset da
  `OutlookSession` quando aplicável).
- `GET /api/account` (singular) — retorna `{provider, email}` da conta ativa ou
  `{provider: null}`.
- `POST /api/scan` — escaneia **a conta ativa**. Conecta conforme o `auth` do
  provedor (basic → `connect_basic`; outlook → `mail_outlook.connect`), chama
  `mail_imap.scan_inbox`, anexa `provider`, agrupa, aplica a lista de já
  descadastrados. `400` se nenhuma conta ativa.
- `POST /api/unsubscribe` — opera na conta ativa; para `mailto`, usa
  `send_mailto_basic` (basic) ou `mail_outlook.send_mailto_unsubscribe` (oauth).
  Mantém a persistência em `unsubscribed.json`.

A chave de agrupamento continua `f"{provider}:{sender_email}"`.

## Frontend — cabeçalho com seletor

Os dois cards fixos (iCloud + Outlook) viram **um card com seletor de provedor**:

```
┌─ Conectar conta ────────────────────────────┐
│  Provedor:  [ Apple/iCloud ▾ ]   ● desconect.│
│  ┌────────────────────────────────────────┐ │
│  │ (basic)  E-mail   [______________]      │ │
│  │          Senha app[______________]      │ │
│  │                         [ Conectar ]    │ │
│  │ (outlook) [ Entrar com a Microsoft ]    │ │
│  └────────────────────────────────────────┘ │
└──────────────────────────────────────────────┘
```

- `<select>` lista os provedores do registro. Trocar o valor mostra o formulário
  certo: campos e-mail + senha de app (basic) **ou** botão "Entrar com a
  Microsoft" + caixa de device code (outlook).
- Hint contextual por provedor (onde gerar a senha de app no Apple/Google; aviso
  do device flow no Outlook).
- Conectado → mostra "Conectado como <email>" + botão Desconectar; o seletor
  fica travado até desconectar.
- A varredura usa a conta ativa. Mantém paleta, tipografia e componentes atuais
  (mesmas classes `.card`, `.btn-*`, `.device-box`).
- `init()` chama `GET /api/account` e restaura o estado conectado (qualquer
  provedor, não só Outlook como hoje).

## Preparo para GitHub

- `git init` + `.gitignore`: `.venv/`, `venv/`, `__pycache__/`, `*.png`,
  `*.Zone.Identifier`, `unsubscribed.json`.
- **Remover o código DEBUG**: campo `raw_list_unsub` do output do `/api/scan`
  em `main.py` e o bloco DEBUG do `render()` no frontend (`index.html`, ~linha
  380, que imprime `http=... | mailto=... | raw=...`).
- `LICENSE` — MIT.
- Atualizar `README.md`:
  - Nova seção **Gmail**: senha de app em `myaccount.google.com` → Segurança →
    Senhas de app (exige verificação em 2 etapas ativa).
  - Nota honesta sobre o client ID público do Outlook: funciona hoje via "public
    client flows"; a Microsoft *poderia* restringi-lo no futuro, e nesse caso o
    fallback é o caminho opcional do Azure (já documentado).

## Testes

Teste unitário do núcleo `mail_imap.scan_inbox` com um IMAP fake (objeto que
implementa `select`/`search`/`fetch`/`logout` devolvendo mensagens montadas em
memória), cobrindo:

- remetente com `List-Unsubscribe` no cabeçalho (link http e mailto);
- one-click (`List-Unsubscribe-Post: List-Unsubscribe=One-Click`);
- fallback: remetente sem link no cabeçalho, link achado no corpo HTML (`deep`);
- agrupamento: várias mensagens do mesmo remetente → um item, `count` correto;
- propagação do link de cabeçalho para o representante do grupo.

Validação manual: conectar uma conta real de cada provedor (Apple, Gmail,
Outlook), escanear e descadastrar 1 item, confirmando que cada caminho de auth
funciona.

## Fora de escopo (YAGNI)

- "IMAP genérico" (host digitado pelo usuário) e Yahoo — o registro deixa isso a
  ~5 linhas de distância, mas não entra agora (Apple/Gmail/Outlook já cobre a
  maioria).
- Multi-conta simultânea — substituída por conta única.
- Escanear pastas além da Inbox.
```
