# Triagem — limpeza de newsletters (Apple/iCloud · Gmail · Outlook)

Ferramenta local (roda na sua maquina, nao em nuvem) que:

0. Voce escolhe **um provedor** (Apple/iCloud, Gmail ou Outlook) e conecta
   aquela conta — uma conta ativa por vez.
1. Le os cabecalhos das mensagens da caixa de entrada dessa conta.
2. Identifica remetentes que enviam o cabecalho padrao `List-Unsubscribe`
   (newsletters, promo, cobranca de e-commerce etc — praticamente todo
   envio em massa legitimo usa esse cabecalho por exigencia do Gmail/Yahoo
   desde 2024).
3. Mostra tudo agrupado por remetente, com checkbox.
4. Ao clicar em "Descadastrar selecionados", executa o metodo de
   descadastramento de cada um (link HTTP one-click, link HTTP comum, ou
   e-mail de unsubscribe) e mostra o resultado.

**Nao ha confirmação garantida.** Nenhum provedor expõe uma API que diga
"voce foi removido da lista". O que a ferramenta confirma é que a
*solicitação* foi aceita (resposta HTTP 200/202, ou e-mail enviado). Itens
marcados como "incerto" valem uma conferência manual depois de alguns dias.

---

## 1. Instalar e rodar

```bash
cd newsletter-unsub
python3 -m venv venv
source venv/bin/activate        # Windows: venv\Scripts\activate
pip install -r requirements.txt
uvicorn main:app --reload --port 8000
```

Abra **http://localhost:8000** no navegador.

Para rodar os testes:

```bash
pip install -r requirements-dev.txt
pytest
```

Tudo fica em memória no processo do `uvicorn`. Nada é salvo em disco —
fechar o servidor (Ctrl+C) apaga as credenciais e os resultados da
varredura. Rode isso só localmente; não tem motivo nenhum (e seria
arriscado) publicar isso na internet com suas credenciais de e-mail.

---

## 2. Conectar o iCloud

1. Acesse [appleid.apple.com](https://appleid.apple.com) → **Seguranca**
   → **Senhas especificas de app** → gerar uma nova.
2. Use seu e-mail e essa senha de app (não a senha normal da Apple ID) no
   formulário do iCloud na interface.

Isso continua funcionando porque a Apple não desativou o IMAP com senha de
app, diferente da Microsoft (ver abaixo).

---

## 3. Conectar o Gmail

Igual ao iCloud, via IMAP com **senha de app** (o Google não desativou o
IMAP com senha de app — só desativou o "less secure apps" com a senha
normal):

1. A conta precisa estar com **verificação em 2 etapas** ativada.
2. Acesse [myaccount.google.com](https://myaccount.google.com) → **Segurança**
   → **Senhas de app** → gerar uma nova.
3. No seletor de provedor da interface escolha **Gmail** e use seu e-mail +
   essa senha de app (não a senha normal da conta Google).

---

## 4. Conectar o Outlook

A Microsoft **desativou completamente** o login usuário+senha (inclusive
senha de app) por IMAP/SMTP em contas Outlook.com/Hotmail — a aplicação
final desse desligamento aconteceu em abril de 2026. Isso **não** significa
que IMAP/SMTP morreram: só o jeito de autenticar mudou, para OAuth2.

Pra não te obrigar a cadastrar um app no Azure (e cair em armadilhas como
o erro `AADSTS5000225` — "tenant blocked due to inactivity", comum em
diretórios Azure criados há tempos e nunca usados, que a Microsoft passou
a bloquear/excluir automaticamente após ~200 dias sem atividade), a
ferramenta usa um **client ID público e multi-tenant do Thunderbird** — o
mesmo identificador que clientes de e-mail open source (Thunderbird,
mutt_oauth2.py) usam há anos para esse propósito. É só um identificador
público do app; o login, a senha e o consentimento continuam 100% seus, na
tela oficial da Microsoft — nada passa por terceiros.

> Por que Thunderbird e não o do "Microsoft Office"? O client ID do Office
> **recusa contas pessoais** (Outlook.com/Hotmail) no fluxo de device code,
> com o erro "use sua conta corporativa ou de estudante". O do Thunderbird é
> registrado justamente para contas pessoais de e-mail via IMAP/SMTP.

Na interface, clique em **"Entrar com a Microsoft"**. Vai aparecer um
código e um link (microsoft.com/devicelogin) — abra o link, digite o
código, faça login normalmente com sua conta Outlook/Hotmail e autorize
os escopos de IMAP/SMTP. Assim que autorizar, a ferramenta conecta
sozinha. **Nada de Azure** — esse é o caminho padrão.

> Nota honesta (já que o projeto é público): esse client ID público
> funciona porque a Microsoft permite "public client flows" nele. É um
> identificador que a Microsoft *poderia* restringir no futuro. Se um dia
> parar de funcionar, o caminho de fallback é registrar o seu próprio app
> no Azure — exatamente a opção opcional descrita logo abaixo.

> Se você preferir usar seu próprio app registrado no Azure em vez do
> client ID público (mais "isolado" do ponto de vista de superfície de
> confiança), troque o valor de `CLIENT_ID` em `mail_outlook.py` pelo
> Application (client) ID do seu app — registrado com permissões
> delegadas `IMAP.AccessAsUser.All`, `SMTP.Send` e `offline_access`, e
> com "Allow public client flows" habilitado. Só cuidado pra não cair no
> mesmo problema de tenant bloqueado por inatividade.

---

## 5. Usar (escanear e descadastrar)

Depois de conectar uma conta:

1. Clique em **"Escanear caixa de entrada"**. A ferramenta lê os cabeçalhos
   das mensagens mais recentes (sem marcar nada como lido) e lista os
   remetentes que têm método de descadastro, **agrupados por remetente** e
   ordenados por quantidade de e-mails.
2. Cada linha mostra o remetente, quantos e-mails ele te mandou, o **método**
   detectado (`one-click`, `link` ou `e-mail`) e o status.
3. Marque as caixas dos que quer remover (ou o checkbox do cabeçalho pra
   selecionar todos) e clique em **"Descadastrar selecionados"**.
4. O status de cada um vira:
   - **sucesso** — a solicitação foi aceita (POST one-click 200/202, ou a
     página confirmou textualmente, ou o e-mail de unsubscribe foi enviado);
   - **clique manual** — a página carregou mas provavelmente exige clicar num
     botão de confirmação que a requisição automática não aciona; use o link
     **"abrir ↗"** ao lado pra resolver na hora;
   - **falhou** — erro técnico de verdade. Passe o mouse no status pra ver o
     motivo exato.

Os e-mails descadastrados com sucesso ficam salvos em `unsubscribed.json` e são
**ignorados nas próximas varreduras** (pra não repetir trabalho). Esse arquivo
fica só na sua máquina e está no `.gitignore`.

Para trocar de conta, clique em **Desconectar** e conecte outro provedor (uma
conta ativa por vez).

---

## 6. Limitações conhecidas

- Só detecta remetentes que enviam o cabeçalho `List-Unsubscribe`. A
  grande maioria das newsletters legítimas envia; e-mails de spam puro ou
  phishing costumam **não** enviar — e nesses casos é melhor mesmo não
  automatizar (clicar em "unsubscribe" de spam/phishing às vezes só
  confirma pro remetente que seu e-mail está ativo).
- Links que exigem clicar em um botão numa página (sem ser o padrão
  one-click RFC 8058) podem não ser processados de fato por uma simples
  requisição GET — esses ficam marcados como "incerto".
- O token OAuth do Outlook expira; se a sessão cair, basta clicar em
  "Entrar com a Microsoft" de novo.
- Pensado para uso pessoal/local, um usuário por vez (sem multiusuário,
  sem persistência, sem fila — varre e descadastra na hora).
