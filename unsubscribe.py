"""
Logica compartilhada para interpretar o cabecalho List-Unsubscribe
(RFC 2369 / RFC 8058) e tentar executar o unsubscribe via HTTP.

Importante: nao existe nenhuma API que confirme, de forma
definitiva, que um remetente parou de te enviar e-mail. Por isso os
status sao:

- "success": alta confianca (one-click POST com 200/202, ou GET 200
  com texto de confirmacao na pagina).
- "needs_manual": o link respondeu 200 mas sem confirmacao textual —
  padrao tipico de pagina com um botao "cancelar inscricao" que so
  funciona via clique/JS, que uma requisicao HTTP simples nao aciona.
  O link e devolvido pro frontend pra voce abrir e confirmar na mao.
- "failed": erro tecnico de verdade (HTTP de erro, timeout, conexao
  recusada etc).
"""

import email
import re
from typing import Dict, List, Optional

import requests
from bs4 import BeautifulSoup

UA = "Mozilla/5.0 (compatible; NewsletterUnsubTool/1.0; +local-personal-use)"

SUCCESS_KEYWORDS = [
    "unsubscribed",
    "you have been removed",
    "successfully removed",
    "descadastr",
    "cancelad",
    "removido",
    "voce foi removido",
    "voce nao recebera mais",
]


def parse_list_unsubscribe(value: Optional[str]) -> Dict[str, Optional[str]]:
    """Recebe o valor cru do header List-Unsubscribe, por exemplo:
    '<mailto:unsub@x.com?subject=unsubscribe>, <https://x.com/u?id=1>'
    e retorna os metodos mailto/http encontrados (ou None).

    Busca a URL/mailto em qualquer lugar da string, sendo tolerante a
    espacos dentro dos <>, quebras de linha (header folding) e formatos
    fora do padrao — o parser antigo exigia que cada parte *comecasse*
    com http/mailto e devolvia None quando havia qualquer ruido antes."""
    if not value:
        return {"mailto": None, "http": None}

    # URLs e mailtos nunca tem espaco literal; removendo todo espaco
    # (incl. quebras de linha do header folding) a URL fica intacta.
    cleaned = re.sub(r"\s+", "", value)

    http_match = re.search(r"https?://[^\s<>]+", cleaned, re.IGNORECASE)
    mailto_match = re.search(r"mailto:[^\s<>]+", cleaned, re.IGNORECASE)
    return {
        "http": http_match.group(0) if http_match else None,
        "mailto": mailto_match.group(0) if mailto_match else None,
    }


# Palavras que indicam um link de descadastro no texto visivel do <a>.
_UNSUB_TEXT_KEYWORDS = [
    "unsubscribe", "un-subscribe", "opt out", "opt-out",
    "descadastr", "cancelar inscri", "cancelar a inscri", "cancelar minha inscri",
    "deixar de receber", "parar de receber", "nao quero mais receber",
    "remover meu", "remover-me", "sair da lista", "desinscrever",
    "gerenciar prefer", "manage preferences", "email preferences",
]
# Palavras que indicam descadastro na propria URL (href).
_UNSUB_HREF_KEYWORDS = [
    "unsubscribe", "unsub", "optout", "opt-out", "opt_out",
    "descadastr", "desinscrever", "remove", "preferences", "list-unsubscribe",
    "email-preferences", "manage-prefs", "/unsub",
]


def extract_html_body(raw_bytes: bytes) -> Optional[str]:
    """Recebe a mensagem crua (bytes) e devolve o HTML concatenado de
    todas as partes text/html (ou None se nao houver)."""
    if not raw_bytes:
        return None
    msg = email.message_from_bytes(raw_bytes)
    html_parts: List[str] = []
    for part in msg.walk():
        if part.get_content_type() == "text/html":
            payload = part.get_payload(decode=True)
            if payload:
                charset = part.get_content_charset() or "utf-8"
                html_parts.append(payload.decode(charset, errors="replace"))
    return "\n".join(html_parts) if html_parts else None


def find_unsubscribe_in_html(html: Optional[str]) -> Optional[str]:
    """Varre o HTML do corpo procurando um link de descadastro. Pontua
    cada <a> pelo texto visivel e pela URL; devolve a melhor URL http(s)
    encontrada (ou None). Usado como fallback quando o cabecalho
    List-Unsubscribe nao traz um link utilizavel."""
    if not html:
        return None

    soup = BeautifulSoup(html, "html.parser")
    best_score = 0
    best_href: Optional[str] = None

    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        if not href.lower().startswith("http"):
            continue
        text = a.get_text(" ", strip=True).lower()
        href_l = href.lower()

        score = 0
        if any(k in text for k in _UNSUB_TEXT_KEYWORDS):
            score += 2
        if any(k in href_l for k in _UNSUB_HREF_KEYWORDS):
            score += 1

        if score > best_score:
            best_score = score
            best_href = href

    return best_href


def try_http_unsubscribe(url: str, one_click: bool) -> Dict[str, str]:
    try:
        if one_click:
            # RFC 8058 - one-click via POST.
            resp = requests.post(
                url,
                data={"List-Unsubscribe": "One-Click"},
                headers={"User-Agent": UA, "Content-Type": "application/x-www-form-urlencoded"},
                timeout=15,
            )
            if resp.status_code in (200, 202):
                return {"status": "success", "detail": f"One-click POST retornou {resp.status_code}"}
            # POST nao funcionou: muitos endpoints "one-click" sao na verdade
            # paginas que processam o descadastro via GET (clique no link).
            # Em vez de desistir, tentamos o GET abaixo.

        resp = requests.get(url, headers={"User-Agent": UA}, timeout=15, allow_redirects=True)
        text = (resp.text or "").lower()

        if resp.status_code != 200:
            # Sem sucesso automatico, mas o link existe — deixa o usuario
            # clicar manualmente (o frontend mostra "abrir ↗").
            return {"status": "needs_manual", "detail": f"HTTP {resp.status_code} — tente o link manualmente"}

        if any(kw in text for kw in SUCCESS_KEYWORDS):
            return {"status": "success", "detail": "Pagina confirmou o descadastramento"}

        return {
            "status": "needs_manual",
            "detail": "Pagina carregou mas exige clique manual (provavel botao de confirmacao)",
        }
    except Exception as e:  # noqa: BLE001
        # Erro de rede do nosso lado nao significa link morto — pode ser
        # bloqueio de automacao. Oferece o clique manual.
        return {"status": "needs_manual", "detail": f"{e} — tente o link manualmente"}
