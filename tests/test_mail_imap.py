"""Testes do nucleo IMAP compartilhado (mail_imap.scan_inbox).

scan_inbox recebe uma conexao IMAP ja aberta e devolve UMA entrada por
mensagem (o agrupamento por remetente acontece depois, em main.py).
Usamos um IMAP fake em memoria para nao depender de rede/conta real.
"""

from email.message import EmailMessage

import mail_imap


class FakeIMAP:
    """IMAP minimo: implementa so o que scan_inbox usa.

    `messages` e uma lista de (header_bytes, full_bytes); os ids IMAP
    sao 1..N na ordem da lista (as mais recentes no final, como no real).
    """

    def __init__(self, messages):
        self.messages = messages

    def select(self, mailbox, readonly=False):
        return ("OK", [str(len(self.messages)).encode()])

    def search(self, charset, criterion):
        ids = b" ".join(str(i + 1).encode() for i in range(len(self.messages)))
        return ("OK", [ids])

    def fetch(self, msg_id, spec):
        idx = int(msg_id) - 1
        header_bytes, full_bytes = self.messages[idx]
        payload = header_bytes if "HEADER" in spec else full_bytes
        return ("OK", [(b"%s (X)" % msg_id, payload)])

    def logout(self):
        return ("OK", [b"bye"])


def make_header(from_, subject, date, list_unsub=None, one_click=False):
    lines = [f"From: {from_}", f"Subject: {subject}", f"Date: {date}"]
    if list_unsub:
        lines.append(f"List-Unsubscribe: {list_unsub}")
    if one_click:
        lines.append("List-Unsubscribe-Post: List-Unsubscribe=One-Click")
    return ("\r\n".join(lines) + "\r\n").encode(), None


def make_html_message(from_, subject, date, html):
    """Mensagem MIME completa (sem List-Unsubscribe no cabecalho) cujo
    corpo HTML contem um link de descadastro — para testar o fallback."""
    msg = EmailMessage()
    msg["From"] = from_
    msg["Subject"] = subject
    msg["Date"] = date
    msg.set_content("versao texto")
    msg.add_alternative(html, subtype="html")
    full = msg.as_bytes()
    # cabecalho-only: tudo antes do corpo
    header_only = full.split(b"\r\n\r\n", 1)[0] + b"\r\n"
    return header_only, full


def test_extracts_http_unsubscribe_link_from_header():
    msgs = [make_header("Promo <promo@news.com>", "50% off",
                        "Tue, 01 Jan 2026 10:00:00 +0000",
                        list_unsub="<https://news.com/unsub?id=1>")]
    out = mail_imap.scan_inbox(FakeIMAP(msgs), limit=100, deep=False)

    assert len(out) == 1
    assert out[0]["sender_email"] == "promo@news.com"
    assert out[0]["sender_name"] == "Promo"
    assert out[0]["list_unsubscribe"] == "<https://news.com/unsub?id=1>"
    assert out[0]["list_unsubscribe_post"] is False


def test_detects_one_click_post():
    msgs = [make_header("News <a@b.com>", "x", "Tue, 01 Jan 2026 10:00:00 +0000",
                        list_unsub="<https://b.com/u>", one_click=True)]
    out = mail_imap.scan_inbox(FakeIMAP(msgs), limit=100, deep=False)

    assert out[0]["list_unsubscribe_post"] is True


def test_propagates_header_link_to_first_message_of_same_sender():
    # Duas mensagens do mesmo remetente; so a 2a traz o List-Unsubscribe.
    # A 1a (representante do grupo) deve receber o link propagado.
    d = "Tue, 01 Jan 2026 10:00:00 +0000"
    msgs = [
        make_header("Loja <loja@x.com>", "msg sem link", d),
        make_header("Loja <loja@x.com>", "msg com link", d,
                    list_unsub="<https://x.com/unsub>"),
    ]
    out = mail_imap.scan_inbox(FakeIMAP(msgs), limit=100, deep=False)

    assert out[0]["list_unsubscribe"] == "<https://x.com/unsub>"


def test_html_fallback_finds_link_when_deep():
    html = '<html><body><a href="https://x.com/unsubscribe">Unsubscribe</a></body></html>'
    msgs = [make_html_message("Loja <loja@x.com>", "promo", "Tue, 01 Jan 2026 10:00:00 +0000", html)]
    out = mail_imap.scan_inbox(FakeIMAP(msgs), limit=100, deep=True)

    assert out[0]["list_unsubscribe"] == "<https://x.com/unsubscribe>"


def test_no_html_fallback_when_deep_false():
    html = '<html><body><a href="https://x.com/unsubscribe">Unsubscribe</a></body></html>'
    msgs = [make_html_message("Loja <loja@x.com>", "promo", "Tue, 01 Jan 2026 10:00:00 +0000", html)]
    out = mail_imap.scan_inbox(FakeIMAP(msgs), limit=100, deep=False)

    assert out[0]["list_unsubscribe"] is None
