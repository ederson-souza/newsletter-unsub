"""
Newsletter Unsubscriber — ferramenta local para escanear sua caixa
de entrada (Apple/iCloud, Gmail ou Outlook) em busca de newsletters/
promo e descadastrar em lote as que voce escolher.

Rodar:
    pip install -r requirements.txt
    uvicorn main:app --reload --port 8000

Depois abra http://localhost:8000 no navegador.

Tudo roda na sua maquina. As credenciais ficam apenas em memoria
(no processo do uvicorn) e nunca sao salvas em disco. Ao fechar o
servidor, tudo e perdido — e proposital. Uma conta ativa por vez.
"""

import json
from pathlib import Path
from typing import Dict, List, Optional

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

import mail_imap
import mail_outlook
from unsubscribe import parse_list_unsubscribe, try_http_unsubscribe

app = FastAPI(title="Newsletter Unsubscriber")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def no_cache(request, call_next):
    # Ferramenta local: nunca deixar o navegador servir HTML/JS antigo do cache.
    resp = await call_next(request)
    resp.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
    return resp


UNSUB_LIST_PATH = Path("unsubscribed.json")


# --------------------------------------------------------- provedores -----
# host/porta + estrategia de auth de cada provedor. Adicionar Yahoo ou um
# "IMAP generico" no futuro e so acrescentar uma entrada aqui.
PROVIDERS: Dict[str, Dict] = {
    "icloud": {
        "label": "Apple/iCloud",
        "imap": ("imap.mail.me.com", 993),
        "smtp": ("smtp.mail.me.com", 587),
        "auth": "basic",
    },
    "gmail": {
        "label": "Gmail",
        "imap": ("imap.gmail.com", 993),
        "smtp": ("smtp.gmail.com", 587),
        "auth": "basic",
    },
    "outlook": {
        "label": "Outlook",
        "imap": ("outlook.office365.com", 993),
        "smtp": ("smtp.office365.com", 587),
        "auth": "oauth",
    },
}


def load_unsubbed() -> set:
    if UNSUB_LIST_PATH.exists():
        return set(json.loads(UNSUB_LIST_PATH.read_text()))
    return set()


def save_unsubbed(emails: set) -> None:
    UNSUB_LIST_PATH.write_text(json.dumps(sorted(emails), ensure_ascii=False, indent=2))


# Estado em memoria, uso pessoal/local, UMA conta ativa por processo.
SESSION: Dict = {
    "provider": None,       # "icloud" | "gmail" | "outlook"
    "email": None,
    "app_password": None,   # so para provedores basic
    "newsletters": {},      # key -> dict
}


def active_provider_connected() -> bool:
    prov = SESSION["provider"]
    if not prov:
        return False
    if PROVIDERS[prov]["auth"] == "oauth":
        return mail_outlook.outlook_session.status == "success"
    return bool(SESSION["app_password"])


# ---------------------------------------------------------------- models --
class ConnectRequest(BaseModel):
    provider: str
    email: str
    app_password: str


class ScanRequest(BaseModel):
    limit_per_account: int = 1000
    deep: bool = True  # ler corpo HTML quando o cabecalho nao tem link


class UnsubscribeRequest(BaseModel):
    keys: List[str]


# ----------------------------------------------------------- connect ------
@app.post("/api/connect")
def connect(req: ConnectRequest):
    """Conecta um provedor de Basic Auth (senha de app): iCloud/Gmail."""
    prov = PROVIDERS.get(req.provider)
    if not prov:
        raise HTTPException(400, f"Provedor desconhecido: {req.provider}")
    if prov["auth"] != "basic":
        raise HTTPException(400, f"{prov['label']} nao usa senha de app — use o login proprio")

    host, port = prov["imap"]
    try:
        imap = mail_imap.connect_basic(host, port, req.email, req.app_password)
        imap.logout()
    except Exception as e:  # noqa: BLE001
        raise HTTPException(400, f"Falha ao conectar em {prov['label']}: {e}") from e

    SESSION.update(provider=req.provider, email=req.email, app_password=req.app_password)
    return {"status": "ok", "provider": req.provider, "email": req.email}


@app.post("/api/disconnect")
def disconnect():
    if SESSION["provider"] == "outlook":
        mail_outlook.outlook_session.reset()
    SESSION.update(provider=None, email=None, app_password=None, newsletters={})
    return {"status": "ok"}


@app.get("/api/account")
def account_status():
    if not active_provider_connected():
        return {"provider": None, "email": None}
    return {"provider": SESSION["provider"], "email": SESSION["email"]}


# ------------------------------------------------------------ outlook -----
@app.post("/api/outlook/device-start")
def outlook_device_start():
    try:
        info = mail_outlook.outlook_session.start_device_flow()
    except Exception as e:  # noqa: BLE001
        raise HTTPException(400, str(e)) from e
    return info


@app.get("/api/outlook/device-status")
def outlook_device_status():
    s = mail_outlook.outlook_session
    if s.status == "success":
        # promove a conta do Outlook a conta ativa
        SESSION.update(provider="outlook", email=s.email, app_password=None)
    return {"status": s.status, "error": s.error}


# ----------------------------------------------------------------- scan ---
@app.post("/api/scan")
def scan(req: ScanRequest):
    if not active_provider_connected():
        raise HTTPException(400, "Nenhuma conta conectada")

    prov_name = SESSION["provider"]
    prov = PROVIDERS[prov_name]

    if prov["auth"] == "oauth":
        raw_messages = mail_outlook.scan_inbox(req.limit_per_account, req.deep)
    else:
        host, port = prov["imap"]
        imap = mail_imap.connect_basic(host, port, SESSION["email"], SESSION["app_password"])
        try:
            raw_messages = mail_imap.scan_inbox(imap, req.limit_per_account, req.deep)
        finally:
            imap.logout()

    for m in raw_messages:
        m["provider"] = prov_name

    already_unsubbed = load_unsubbed()
    grouped: Dict[str, Dict] = {}
    skipped = 0
    for m in raw_messages:
        if not m.get("list_unsubscribe"):
            continue  # so listamos remetentes com metodo de unsubscribe identificavel

        if m["sender_email"] in already_unsubbed:
            skipped += 1
            continue

        key = f"{m['provider']}:{m['sender_email']}"
        if key not in grouped:
            parsed = parse_list_unsubscribe(m["list_unsubscribe"])
            grouped[key] = {
                "key": key,
                "provider": m["provider"],
                "sender_name": m["sender_name"],
                "sender_email": m["sender_email"],
                "count": 0,
                "last_subject": m["subject"],
                "last_date": m["date"],
                "mailto": parsed["mailto"],
                "http": parsed["http"],
                "one_click": m.get("list_unsubscribe_post", False),
                "status": "pending",
                "detail": None,
            }
        grouped[key]["count"] += 1

    SESSION["newsletters"] = grouped
    items = sorted(grouped.values(), key=lambda x: -x["count"])
    return {"newsletters": items, "total_scanned": len(raw_messages), "skipped_unsubbed": skipped}


# ----------------------------------------------------------- unsubscribe --
@app.post("/api/unsubscribe")
def unsubscribe(req: UnsubscribeRequest):
    prov_name = SESSION["provider"]
    prov = PROVIDERS.get(prov_name) if prov_name else None
    results = []

    for key in req.keys:
        item = SESSION["newsletters"].get(key)
        if not item:
            results.append({"key": key, "status": "failed", "detail": "Item nao encontrado na ultima varredura"})
            continue

        if item["http"]:
            outcome = try_http_unsubscribe(item["http"], item["one_click"])
        elif item["mailto"]:
            try:
                _send_mailto(prov, item["mailto"])
                outcome = {"status": "success", "detail": "E-mail de unsubscribe enviado"}
            except Exception as e:  # noqa: BLE001
                outcome = {"status": "failed", "detail": str(e)}
        else:
            outcome = {"status": "failed", "detail": "Sem metodo de unsubscribe disponivel"}

        item["status"] = outcome["status"]
        item["detail"] = outcome["detail"]
        results.append({"key": key, **outcome})

    # Persiste emails com sucesso na lista permanente
    newly_done = {
        SESSION["newsletters"][k]["sender_email"]
        for k in req.keys
        if SESSION["newsletters"].get(k) and SESSION["newsletters"][k]["status"] == "success"
    }
    if newly_done:
        all_unsubbed = load_unsubbed() | newly_done
        save_unsubbed(all_unsubbed)

    return {"results": results}


def _send_mailto(prov: Optional[Dict], mailto_url: str) -> None:
    if not prov:
        raise RuntimeError("Nenhuma conta conectada")
    if prov["auth"] == "oauth":
        mail_outlook.send_mailto_unsubscribe(mailto_url)
    else:
        host, port = prov["smtp"]
        mail_imap.send_mailto_basic(host, port, SESSION["email"], SESSION["app_password"], mailto_url)


# -------------------------------------------------- unsubscribed list ------
@app.get("/api/unsubscribed")
def list_unsubscribed():
    return {"emails": sorted(load_unsubbed())}


@app.delete("/api/unsubscribed/{email}")
def remove_unsubscribed(email: str):
    emails = load_unsubbed()
    emails.discard(email)
    save_unsubbed(emails)
    return {"status": "ok"}


# ------------------------------------------------------------ frontend ----
app.mount("/", StaticFiles(directory="frontend", html=True), name="frontend")
