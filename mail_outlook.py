"""
Conexao com Outlook.com via OAuth 2.0 (device code flow) usando IMAP
e SMTP com autenticacao XOAUTH2 — sem precisar registrar app no Azure.

A Microsoft desativou o Basic Auth (usuario+senha, mesmo senha de
app) para IMAP/SMTP no Outlook.com, mas o protocolo IMAP/SMTP em si
continua funcionando normalmente quando a autenticacao e feita via
OAuth2 (mecanismo SASL XOAUTH2) — e assim que o proprio Outlook
desktop, Thunderbird etc. se conectam hoje.

Para evitar que voce precise cadastrar um app no Azure (passo que
pode falhar se o seu "Default Directory" tiver sido bloqueado por
inatividade — erro AADSTS5000225, comum em contas Azure criadas ha
tempos e nunca usadas), usamos o client_id publico e multi-tenant do
"Outlook Desktop", documentado e usado por projetos open source como
davmail e mutt_oauth2.py. E so um identificador publico do app; a
autenticacao continua sendo 100% sua, com seu login e a tela de
consentimento normal da Microsoft — nenhuma senha passa por terceiros.

Se preferir usar seu proprio app (depois de resolver o tenant
bloqueado), basta trocar CLIENT_ID abaixo.
"""

import imaplib
import smtplib
import threading
from typing import Dict, List, Optional

import msal

import mail_imap

IMAP_HOST = "outlook.office365.com"
IMAP_PORT = 993
SMTP_HOST = "smtp.office365.com"
SMTP_PORT = 587

# Client ID publico do Thunderbird (multi-tenant). Usamos o do Thunderbird em
# vez do "Microsoft Office" (d3590ed6-...) porque o do Office REJEITA contas
# PESSOAIS (Outlook.com/Hotmail) no device flow com o erro "use sua conta
# corporativa/de estudante". O do Thunderbird e registrado para contas pessoais
# de e-mail via IMAP/SMTP — e o que mutt_oauth2.py e afins recomendam.
CLIENT_ID = "9e5f94bc-e8a4-4e73-b8be-63364c29d753"
AUTHORITY = "https://login.microsoftonline.com/common"
# Nao incluir "offline_access"/"openid"/"profile" aqui: o MSAL os reserva e
# adiciona sozinho (passa-los explicitamente gera erro "reserved scope"). O
# refresh token continua vindo normalmente.
SCOPES = [
    "https://outlook.office.com/IMAP.AccessAsUser.All",
    "https://outlook.office.com/SMTP.Send",
]


class OutlookSession:
    def __init__(self) -> None:
        self.app: Optional[msal.PublicClientApplication] = None
        self.flow: Optional[dict] = None
        self.token_result: Optional[dict] = None
        self.email: Optional[str] = None
        self.status: str = "idle"  # idle | pending | success | error
        self.error: Optional[str] = None

    def start_device_flow(self) -> Dict:
        if self.app is None:
            # criado sob demanda: so faz a chamada de rede (OIDC discovery)
            # quando o usuario realmente pede pra conectar o Outlook, sem
            # atrasar/depender disso na subida do servidor.
            self.app = msal.PublicClientApplication(CLIENT_ID, authority=AUTHORITY)
        self.flow = self.app.initiate_device_flow(scopes=SCOPES)
        if "user_code" not in self.flow:
            raise RuntimeError(f"Falha ao iniciar device flow: {self.flow}")
        self.status = "pending"
        self.error = None
        self.token_result = None
        threading.Thread(target=self._poll, daemon=True).start()
        return {
            "user_code": self.flow["user_code"],
            "verification_uri": self.flow["verification_uri"],
            "expires_in": self.flow["expires_in"],
        }

    def _poll(self) -> None:
        try:
            result = self.app.acquire_token_by_device_flow(self.flow)
            if result and "access_token" in result:
                self.token_result = result
                claims = result.get("id_token_claims") or {}
                self.email = claims.get("preferred_username") or claims.get("email")
                self.status = "success"
            else:
                self.status = "error"
                self.error = (result or {}).get("error_description", "Falha desconhecida")
        except Exception as e:  # noqa: BLE001
            self.status = "error"
            self.error = str(e)

    def reset(self) -> None:
        """Esquece a conta conectada (usado no disconnect)."""
        self.flow = None
        self.token_result = None
        self.email = None
        self.status = "idle"
        self.error = None

    def get_token(self) -> Optional[str]:
        if not self.token_result:
            return None
        accounts = self.app.get_accounts()
        if accounts:
            refreshed = self.app.acquire_token_silent(SCOPES, account=accounts[0])
            if refreshed and "access_token" in refreshed:
                self.token_result = refreshed
        return self.token_result.get("access_token")


outlook_session = OutlookSession()


def _xoauth2_string(username: str, access_token: str) -> str:
    return f"user={username}\x01auth=Bearer {access_token}\x01\x01"


def connect() -> imaplib.IMAP4_SSL:
    token = outlook_session.get_token()
    if not token or not outlook_session.email:
        raise RuntimeError("Outlook nao conectado")
    imap = imaplib.IMAP4_SSL(IMAP_HOST, IMAP_PORT)
    auth_string = _xoauth2_string(outlook_session.email, token)
    imap.authenticate("XOAUTH2", lambda _resp: auth_string.encode())
    return imap


def scan_inbox(limit: int = 500, deep: bool = True) -> List[Dict]:
    """Abre a conexao XOAUTH2 e delega a varredura ao nucleo compartilhado."""
    imap = connect()
    try:
        return mail_imap.scan_inbox(imap, limit, deep)
    finally:
        imap.logout()


def send_mailto_unsubscribe(mailto_url: str) -> None:
    token = outlook_session.get_token()
    if not token or not outlook_session.email:
        raise RuntimeError("Outlook nao conectado")

    to_addr, msg = mail_imap.build_mailto_message(outlook_session.email, mailto_url)

    auth_string = _xoauth2_string(outlook_session.email, token)
    smtp = smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=20)
    try:
        smtp.ehlo()
        smtp.starttls()
        smtp.ehlo()
        smtp.auth("XOAUTH2", lambda: auth_string, initial_response_ok=True)
        smtp.sendmail(outlook_session.email, [to_addr], msg.as_string())
    finally:
        smtp.quit()
