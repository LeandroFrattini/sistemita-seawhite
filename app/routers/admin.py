import logging
import re
import secrets
import tempfile
import threading
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile, status
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from sqlalchemy.orm import Session

from sqlalchemy import select

from .. import respaldo
from ..auth import admin_required, gate_ok, hash_password
from ..database import get_db
from ..models import EventTemplate, OperatedVessel, ReportLog, Terminal, User, Voucher
from ..service import CC_KEY, DEFAULT_CC, SIGNATURE_KEY, all_terminals, get_setting, set_setting, split_emails

FLAMMABLE_LIST_KEY = "flammable_list_emails"
from ..templating import templates

router = APIRouter(prefix="/admin")
log = logging.getLogger("app.admin")


ADMIN_TABS = {"usuarios", "terminales", "wordings", "mails", "clientes", "registros"}

USUARIO_VALIDO = re.compile(r"^[A-Za-z0-9._-]{2,60}$")
AVISOS_USUARIO = {
    "usuario_invalido": "El usuario tiene que tener entre 2 y 60 caracteres: letras, números, punto, guion o guion bajo (sin espacios).",
    "usuario_existente": "Ya existe otro usuario con ese nombre. Elegí uno distinto.",
}


@router.get("", response_class=HTMLResponse)
def admin_home(
    request: Request, tab: str = "usuarios", err: str = "", cambiado: str = "",
    db: Session = Depends(get_db), user: User = Depends(admin_required),
):
    tab = tab if tab in ADMIN_TABS else "usuarios"
    users = db.query(User).order_by(User.username).all()
    logs = db.query(ReportLog).order_by(ReportLog.generated_at.desc()).limit(50).all()
    events = db.scalars(select(EventTemplate).order_by(EventTemplate.category, EventTemplate.text))
    return templates.TemplateResponse(
        request,
        "admin/home.html",
        {
            "user": user,
            "tab": tab,
            "users": users,
            "aviso_usuario": AVISOS_USUARIO.get(err, ""),
            "usuario_cambiado": cambiado[:60],
            "terminals": all_terminals(db),
            "logs": logs,
            "events": list(events),
            "signature_html": get_setting(db, SIGNATURE_KEY, ""),
            "report_cc": get_setting(db, CC_KEY, DEFAULT_CC),
            "flammable_list_emails": split_emails(get_setting(db, FLAMMABLE_LIST_KEY, "")),
            "voucher_bloqueo": __import__("app.vouchers_lib", fromlist=["bloqueo_activo"]).bloqueo_activo(db),
        },
    )


@router.post("/voucher-bloqueo")
def voucher_bloqueo(db: Session = Depends(get_db), admin: User = Depends(admin_required), activo: str = Form("")):
    """Prende o apaga el bloqueo del voucher (quien carga los datos de un barco queda clavado en su voucher)."""
    from ..vouchers_lib import set_bloqueo

    set_bloqueo(db, activo == "1")
    return RedirectResponse("/admin?tab=usuarios&bloqueo=1", status_code=303)


@router.post("/flammable-list")
def save_flammable_list(
    db: Session = Depends(get_db),
    admin: User = Depends(admin_required),
    flammable_list: str = Form(""),
):
    # se suma a lo que ya habia cargado (igual que "Agregar mails" en Clientes)
    existing = split_emails(get_setting(db, FLAMMABLE_LIST_KEY, ""))
    lower = {e.lower() for e in existing}
    for e in split_emails(flammable_list):
        if e.lower() not in lower:
            existing.append(e)
            lower.add(e.lower())
    set_setting(db, FLAMMABLE_LIST_KEY, ", ".join(existing))
    return RedirectResponse("/admin?tab=mails#sec-flam", status_code=302)


@router.post("/flammable-list/mail-remove")
def remove_flammable_mail(
    email: str = "",
    db: Session = Depends(get_db),
    admin: User = Depends(admin_required),
):
    target = email.strip().lower()
    remaining = [e for e in split_emails(get_setting(db, FLAMMABLE_LIST_KEY, "")) if e.lower() != target]
    set_setting(db, FLAMMABLE_LIST_KEY, ", ".join(remaining))
    return RedirectResponse("/admin?tab=mails#sec-flam", status_code=302)


@router.post("/signature")
def save_signature(
    db: Session = Depends(get_db),
    admin: User = Depends(admin_required),
    signature_html: str = Form(""),
):
    set_setting(db, SIGNATURE_KEY, signature_html.strip())
    return RedirectResponse("/admin?tab=mails#sec-firma", status_code=302)


@router.post("/report-cc")
def save_report_cc(
    db: Session = Depends(get_db),
    admin: User = Depends(admin_required),
    report_cc: str = Form(""),
):
    set_setting(db, CC_KEY, report_cc.strip())
    return RedirectResponse("/admin?tab=mails#sec-cc", status_code=302)


# --- Usuarios ------------------------------------------------------------- #
@router.post("/users")
def create_user(
    db: Session = Depends(get_db),
    admin: User = Depends(admin_required),
    username: str = Form(...),
    full_name: str = Form(""),
    password: str = Form(""),
    is_admin: str = Form(""),
    is_pda_admin: str = Form(""),
    is_administracion: str = Form(""),
):
    username = username.strip()
    if username and not db.query(User).filter(User.username == username).first():
        # si no cargaste contraseña, arranca igual al usuario -- se le va a
        # pedir que la cambie en el primer login
        initial_pw = password.strip() or username
        db.add(
            User(
                username=username,
                full_name=full_name.strip(),
                password_hash=hash_password(initial_pw),
                is_admin=is_admin == "on",
                is_pda_admin=is_pda_admin == "on",
                is_administracion=is_administracion == "on",
                is_active=True,
                must_change_password=True,
            )
        )
        db.commit()
    return RedirectResponse("/admin?tab=usuarios", status_code=302)


@router.post("/users/{user_id}")
def update_user(
    user_id: int,
    db: Session = Depends(get_db),
    admin: User = Depends(admin_required),
    username: str = Form(""),
    full_name: str = Form(""),
    password: str = Form(""),
    is_admin: str = Form(""),
    is_pda_admin: str = Form(""),
    is_administracion: str = Form(""),
    is_active: str = Form(""),
):
    u = db.get(User, user_id)
    renombrado = ""
    if u:
        nuevo = username.strip()
        if nuevo and nuevo != u.username:  # cambio de usuario: la contraseña y la sesion siguen igual
            if not USUARIO_VALIDO.match(nuevo):
                return RedirectResponse(f"/admin?tab=usuarios&err=usuario_invalido#usr-{user_id}", status_code=302)
            if any(x.username.lower() == nuevo.lower() for x in db.query(User).filter(User.id != u.id)):
                return RedirectResponse(f"/admin?tab=usuarios&err=usuario_existente#usr-{user_id}", status_code=302)
            viejo, u.username, renombrado = u.username, nuevo, nuevo
            # lo que se asigna a una persona por su usuario (el voucher que tiene que completar) la sigue
            db.query(OperatedVessel).filter(OperatedVessel.completado_por == viejo).update({"completado_por": nuevo})
            db.query(Voucher).filter(Voucher.bloqueo_user == viejo).update({"bloqueo_user": nuevo})
            logging.getLogger("seguridad").warning("usuario renombrado %s -> %s por admin=%s", viejo, nuevo, admin.username)
        u.full_name = full_name.strip()
        u.is_admin = is_admin == "on"
        u.is_pda_admin = is_pda_admin == "on"
        u.is_administracion = is_administracion == "on"
        u.is_active = is_active == "on"
        if password.strip():
            # resetear la clave: no se puede "ver" la vieja, pero se pone una
            # nueva y se le exige cambiarla apenas entre
            u.password_hash = hash_password(password.strip())
            u.must_change_password = True
        db.commit()
    return RedirectResponse(f"/admin?tab=usuarios{'&cambiado=' + renombrado if renombrado else ''}#usr-{user_id}", status_code=302)


@router.post("/users/{user_id}/reset-2fa")
def reset_user_2fa(
    user_id: int,
    db: Session = Depends(get_db),
    admin: User = Depends(admin_required),
):
    """Para quien perdio el celular: borra su segundo factor. Si su perfil lo
    exige, tendra que volver a activarlo en el proximo ingreso."""
    u = db.get(User, user_id)
    if u:
        u.totp_secret_enc = ""
        u.totp_enabled = False
        u.totp_last_step = 0
        u.totp_recovery = ""
        db.commit()
        logging.getLogger("seguridad").warning("2fa reiniciado usuario=%s por admin=%s", u.username, admin.username)
    return RedirectResponse(f"/admin?tab=usuarios#usr-{user_id}", status_code=302)


# --- Terminales --------------------------------------------------------- #
@router.post("/terminals")
def create_terminal(
    db: Session = Depends(get_db),
    admin: User = Depends(admin_required),
    code: str = Form(...),
    name: str = Form(""),
    berth_label: str = Form(""),
    kind: str = Form("GRAIN"),
    sort_order: int = Form(100),
    exclude_from_excel: str = Form(""),
    simple_columns: str = Form(""),
    hide_shipper: str = Form(""),
    hide_destination: str = Form(""),
):
    db.add(
        Terminal(
            code=code.strip(),
            name=name.strip(),
            berth_label=berth_label.strip(),
            kind="FLAMMABLE" if kind.upper() == "FLAMMABLE" else "GRAIN",
            sort_order=sort_order,
            active=True,
            exclude_from_excel=exclude_from_excel == "on",
            simple_columns=simple_columns == "on",
            hide_shipper=hide_shipper == "on",
            hide_destination=hide_destination == "on",
        )
    )
    db.commit()
    return RedirectResponse("/admin?tab=terminales", status_code=302)


@router.post("/terminals/{terminal_id}")
def update_terminal(
    terminal_id: int,
    db: Session = Depends(get_db),
    admin: User = Depends(admin_required),
    code: str = Form(...),
    name: str = Form(""),
    berth_label: str = Form(""),
    kind: str = Form("GRAIN"),
    sort_order: int = Form(100),
    active: str = Form(""),
    exclude_from_excel: str = Form(""),
    simple_columns: str = Form(""),
    hide_shipper: str = Form(""),
    hide_destination: str = Form(""),
):
    t = db.get(Terminal, terminal_id)
    if t:
        t.code = code.strip()
        t.name = name.strip()
        t.berth_label = berth_label.strip()
        t.kind = "FLAMMABLE" if kind.upper() == "FLAMMABLE" else "GRAIN"
        t.sort_order = sort_order
        t.active = active == "on"
        t.exclude_from_excel = exclude_from_excel == "on"
        t.simple_columns = simple_columns == "on"
        t.hide_shipper = hide_shipper == "on"
        t.hide_destination = hide_destination == "on"
        db.commit()
    return RedirectResponse(f"/admin?tab=terminales#trm-{terminal_id}", status_code=302)


# --- Eventos (biblioteca) ------------------------------------------------ #
@router.post("/events")
def create_event_template(
    db: Session = Depends(get_db),
    admin: User = Depends(admin_required),
    category: str = Form(""),
    text: str = Form(...),
):
    """Devuelve JSON (no redirect) -- el form de "+ Agregar wording" lo
    manda por fetch e inserta la fila el mismo sin recargar la pagina, asi
    no se pierde el scroll ni se cierran las categorias ya abiertas."""
    if not text.strip():
        return JSONResponse({"ok": False, "error": "falta el texto"}, status_code=400)
    cat = category.strip().upper() or "GENERAL"
    e = EventTemplate(category=cat, text=text.strip(), active=True)
    db.add(e)
    db.commit()
    return {"ok": True, "id": e.id, "category": e.category, "text": e.text}


@router.post("/events/{event_id}")
def update_event_template(
    event_id: int,
    db: Session = Depends(get_db),
    admin: User = Depends(admin_required),
    category: str = Form(""),
    text: str = Form(...),
    active: str = Form(""),
):
    e = db.get(EventTemplate, event_id)
    if e:
        e.category = category.strip().upper() or "GENERAL"
        e.text = text.strip()
        e.active = active == "on"
        db.commit()
    return RedirectResponse("/admin?tab=wordings#sec-events", status_code=302)


@router.post("/events/{event_id}/borrar")
def delete_event_template(
    event_id: int,
    db: Session = Depends(get_db),
    admin: User = Depends(admin_required),
):
    e = db.get(EventTemplate, event_id)
    if e:
        db.delete(e)
        db.commit()
    return RedirectResponse("/admin?tab=wordings#sec-events", status_code=302)


# ------------------------------------------------------------------------------------------------ respaldo de la base de datos
# Descargar un respaldo completo y cargar uno (por ejemplo, al mudar el sistema a otra cuenta). Solo administradores, y con la contraseña puesta hace poco.
RESPALDO_DIR = Path(tempfile.gettempdir()) / "sistemita_respaldos"   # el ZIP subido espera aca entre la vista previa y la confirmacion
RESPALDO_VIGENCIA = 30 * 60                                          # segundos que vale una vista previa
_cargando = threading.Lock()                                         # una sola carga a la vez
TOKEN = re.compile(r"^[0-9a-f]{32}$")


def respaldo_required(request: Request, user: User = Depends(admin_required)) -> User:
    """Administrador que puso su contraseña hace poco (la misma doble seguridad de Serenos y Encargados): si no, se la pide y vuelve."""
    if not gate_ok(request, user):
        raise HTTPException(status_code=status.HTTP_303_SEE_OTHER, headers={"Location": "/administracion/acceso-datos?next=" + quote("/admin/respaldo", safe="")})
    return user


def _limpiar_pendientes() -> None:
    RESPALDO_DIR.mkdir(parents=True, exist_ok=True)
    for f in RESPALDO_DIR.glob("*.zip"):
        if time.time() - f.stat().st_mtime > RESPALDO_VIGENCIA:
            f.unlink(missing_ok=True)


def _pantalla(request: Request, user: User, db: Session, **extra):
    return templates.TemplateResponse(request, "admin/respaldo.html", {"user": user, "hoy": respaldo.contar(db.connection()), "vista": None, "error": "", "token": "", **extra})


@router.get("/respaldo", response_class=HTMLResponse)
def respaldo_page(request: Request, db: Session = Depends(get_db), user: User = Depends(respaldo_required)):
    return _pantalla(request, user, db)


@router.get("/respaldo/descargar")
def respaldo_descargar(db: Session = Depends(get_db), user: User = Depends(respaldo_required)):
    datos = respaldo.generar_zip(db.connection())
    log.warning("respaldo de la base descargado por %s (%d bytes)", user.username, len(datos))
    nombre = f"respaldo-{datetime.now().strftime('%Y-%m-%d_%H-%M')}.zip"
    return Response(content=datos, media_type="application/zip", headers={"Content-Disposition": f'attachment; filename="{nombre}"', "Cache-Control": "no-store"})


@router.post("/respaldo/previsualizar", response_class=HTMLResponse)
async def respaldo_previsualizar(request: Request, archivo: UploadFile = File(None), db: Session = Depends(get_db), user: User = Depends(respaldo_required)):
    """Lee el ZIP y muestra que cambiaria, sin tocar la base. Recien con la confirmacion se carga."""
    try:
        datos = await archivo.read(respaldo.MAX_ZIP + 1) if archivo is not None else b""
        info = respaldo.leer_zip(datos)
    except respaldo.RespaldoInvalido as e:
        return _pantalla(request, user, db, error=str(e))
    _limpiar_pendientes()
    token = secrets.token_hex(16)
    (RESPALDO_DIR / f"{token}.zip").write_bytes(datos)
    return _pantalla(request, user, db, vista=respaldo.previsualizar(db.connection(), info), token=token)


@router.post("/respaldo/aplicar", response_class=HTMLResponse)
async def respaldo_aplicar(request: Request, token: str = Form(""), confirmacion: str = Form(""), descargado: str = Form(""),
                           db: Session = Depends(get_db), user: User = Depends(respaldo_required)):
    ruta = RESPALDO_DIR / f"{token}.zip"
    if not TOKEN.match(token) or not ruta.exists() or time.time() - ruta.stat().st_mtime > RESPALDO_VIGENCIA:
        return _pantalla(request, user, db, error="La vista previa venció o no existe. Volvé a subir el ZIP.")
    if confirmacion.strip().upper() != "CARGAR" or not descargado:
        return _pantalla(request, user, db, error="Falta confirmar: escribí CARGAR y tildá que descargaste el respaldo actual.", vista=respaldo.previsualizar(db.connection(), respaldo.leer_zip(ruta.read_bytes())), token=token)
    if not _cargando.acquire(blocking=False):
        return _pantalla(request, user, db, error="Ya hay una carga en curso. Esperá a que termine.")
    usuario = user.username
    try:
        try:
            cargadas = respaldo.restaurar(db.connection(), ruta.read_bytes())  # todo o nada, dentro de la transaccion de esta pantalla
            db.commit()
        except Exception as e:
            db.rollback()
            log.exception("respaldo: NO se pudo cargar (usuario=%s)", usuario)
            motivo = str(e) if isinstance(e, respaldo.RespaldoInvalido) else "Error inesperado. No se cambió nada."
            return _pantalla(request, user, db, error="NO SE CARGÓ NADA. " + motivo)
    finally:
        _cargando.release()
    ruta.unlink(missing_ok=True)
    log.warning("respaldo de la base CARGADO por %s: %d tablas, %d filas", usuario, len(cargadas), sum(cargadas.values()))
    return templates.TemplateResponse(request, "admin/respaldo_listo.html", {"tablas": len(cargadas), "filas": sum(cargadas.values())})
