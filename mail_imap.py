"""Nucleo IMAP compartilhado entre todos os provedores.

A unica coisa que muda de um provedor para outro e a forma de
*autenticar* (senha de app via Basic Auth no iCloud/Gmail, ou XOAUTH2
no Outlook) e os hosts/portas. A varredura da caixa de entrada e o
envio de e-mail de unsubscribe sao identicos — vivem aqui.

`scan_inbox` recebe uma conexao IMAP **ja aberta e autenticada** e nao
fecha a conexao: quem abriu (main.py) e dono do ciclo de vida.
"""

import imaplib
import smtplib
from email import message_from_bytes
from email.header import decode_header
from email.mime.text import MIMEText
from email.utils import parseaddr
from typing import Dict, List
from urllib.parse import parse_qs, urlparse

from unsubscribe import extract_html_body, find_unsubscribe_in_html


def decode_mime_words(s: str) -> str:
    if not s:
        return ""
    parts = []
    for text, enc in decode_header(s):
        if isinstance(text, bytes):
            parts.append(text.decode(enc or "utf-8", errors="replace"))
        else:
            parts.append(text)
    return "".join(parts)


def connect_basic(host: str, port: int, email_addr: str, password: str) -> imaplib.IMAP4_SSL:
    """Conexao IMAP com Basic Auth (senha especifica de app)."""
    imap = imaplib.IMAP4_SSL(host, port)
    imap.login(email_addr, password)
    return imap


def scan_inbox(imap, limit: int = 500, deep: bool = True) -> List[Dict]:
    """Le os cabecalhos (BODY.PEEK[HEADER]) das mensagens mais recentes,
    sem marcar nada como lido. Devolve UMA entrada por mensagem.

    Quando `deep` esta ligado e um remetente nao traz link no cabecalho
    List-Unsubscribe, baixa o corpo de UMA mensagem dele e procura o link
    de descadastro no HTML (fallback). Nao fecha a conexao."""
    imap.select("INBOX", readonly=True)

    status, data = imap.search(None, "ALL")
    if status != "OK":
        raise RuntimeError(f"Falha ao listar mensagens: {status}")

    ids = data[0].split()
    ids = ids[-limit:]  # as mais recentes ficam no final da lista

    results: List[Dict] = []
    first_idx: Dict[str, int] = {}      # addr -> indice do 1o resultado
    header_link: Dict[str, str] = {}    # addr -> primeiro List-Unsubscribe nao vazio
    header_post: Dict[str, bool] = {}   # addr -> one_click do header acima
    msg_id_at: Dict[int, bytes] = {}    # indice -> msg_id (para buscar corpo depois)

    for msg_id in ids:
        status, msg_data = imap.fetch(msg_id, "(BODY.PEEK[HEADER])")
        if status != "OK" or not msg_data or not isinstance(msg_data[0], tuple):
            continue
        raw_header = msg_data[0][1]
        msg = message_from_bytes(raw_header)

        list_unsub = decode_mime_words(msg.get("List-Unsubscribe")) or None
        list_unsub_post = msg.get("List-Unsubscribe-Post") or ""
        name, addr = parseaddr(msg.get("From", ""))
        addr = addr.lower()

        idx = len(results)
        results.append(
            {
                "sender_name": decode_mime_words(name) or addr,
                "sender_email": addr,
                "subject": decode_mime_words(msg.get("Subject", "")),
                "date": msg.get("Date", ""),
                "list_unsubscribe": list_unsub,
                "list_unsubscribe_post": "one-click" in list_unsub_post.lower(),
            }
        )
        msg_id_at[idx] = msg_id
        if addr not in first_idx:
            first_idx[addr] = idx
        if list_unsub and addr not in header_link:
            header_link[addr] = list_unsub
            header_post[addr] = "one-click" in list_unsub_post.lower()

    # Garante que o representante de cada remetente (1o resultado) carregue
    # o link de cabecalho, mesmo que tenha vindo de outra mensagem do grupo.
    for addr, idx in first_idx.items():
        if addr in header_link:
            results[idx]["list_unsubscribe"] = header_link[addr]
            results[idx]["list_unsubscribe_post"] = header_post[addr]

    # Fallback: remetentes sem nenhum link de cabecalho -> ler corpo HTML.
    if deep:
        for addr, idx in first_idx.items():
            if addr in header_link:
                continue
            try:
                st, bd = imap.fetch(msg_id_at[idx], "(BODY.PEEK[])")
                if st != "OK" or not bd or not isinstance(bd[0], tuple):
                    continue
                html = extract_html_body(bd[0][1])
                link = find_unsubscribe_in_html(html)
                if link:
                    results[idx]["list_unsubscribe"] = f"<{link}>"
            except Exception:  # noqa: BLE001
                continue

    return results


def _parse_mailto(mailto_url: str):
    raw = mailto_url.strip().lstrip("<").rstrip(">")
    parsed = urlparse(raw)
    qs = parse_qs(parsed.query)
    return parsed.path, qs.get("subject", ["unsubscribe"])[0], qs.get("body", [""])[0]


def build_mailto_message(from_addr: str, mailto_url: str):
    """Monta a MIMEText do e-mail de unsubscribe a partir do mailto:."""
    to_addr, subject, body = _parse_mailto(mailto_url)
    msg = MIMEText(body)
    msg["Subject"] = subject
    msg["From"] = from_addr
    msg["To"] = to_addr
    return to_addr, msg


def send_mailto_basic(smtp_host: str, smtp_port: int, email_addr: str, password: str, mailto_url: str) -> None:
    """Envia o e-mail de unsubscribe via SMTP com Basic Auth."""
    to_addr, msg = build_mailto_message(email_addr, mailto_url)
    smtp = smtplib.SMTP(smtp_host, smtp_port, timeout=20)
    try:
        smtp.starttls()
        smtp.login(email_addr, password)
        smtp.sendmail(email_addr, [to_addr], msg.as_string())
    finally:
        smtp.quit()
