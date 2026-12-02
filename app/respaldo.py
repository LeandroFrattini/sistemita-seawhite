"""Respaldo y carga de la base de datos COMPLETA del sistema (Administración general → Respaldo de la base, y scripts/copiar_base.py).

- `generar_zip`: un ZIP con todas las tablas (una línea JSON por fila) y un resumen con la cantidad de filas de cada una.
- `leer_zip` / `previsualizar`: leen un ZIP (con topes de tamaño y de nombres, porque viene de afuera) y comparan con lo que hay hoy.
- `restaurar`: reemplaza el contenido de las tablas por el del ZIP, TODO O NADA: se hace dentro de la transacción de quien llama; si algo falla (o las
  cantidades no coinciden con el resumen) se lanza RespaldoInvalido y quien llama deshace todo, así que la base queda exactamente como estaba.
Solo toca las tablas que el sistema conoce y que vienen en el ZIP; una tabla que no viene queda como está.
"""
from __future__ import annotations

import base64
import io
import json
import re
import zipfile
from datetime import date, datetime

from sqlalchemy import Date, DateTime, LargeBinary, Numeric, func, inspect, select, text

from .database import Base
from . import models  # noqa: F401  (registra todas las tablas)

FORMATO = 1
MAX_ZIP = 60 * 1024 * 1024            # el ZIP que se sube
MAX_TOTAL = 400 * 1024 * 1024         # lo que ocupa todo ya descomprimido
MAX_ARCHIVOS = 300
LOTE = 500
NOMBRE_ARCHIVO = re.compile(r"^[a-z0-9_]{1,80}\.jsonl$")


class RespaldoInvalido(ValueError):
    """El ZIP no sirve o no se pudo cargar (con el motivo para mostrarle a quien lo subió)."""


def tablas() -> list:
    """Las tablas del sistema en orden de dependencia (primero las que no dependen de nadie)."""
    return list(Base.metadata.sorted_tables)


# ------------------------------------------------------------------------------------------------------------------ valores <-> archivo
def a_json(col, v):
    if v is None:
        return None
    if isinstance(col.type, LargeBinary):
        return base64.b64encode(bytes(v)).decode()
    if isinstance(col.type, (DateTime, Date)):
        return v.isoformat()
    if isinstance(col.type, Numeric):
        return str(v)
    return v


def de_json(col, v):
    if v is None:
        return None
    if isinstance(col.type, LargeBinary):
        return base64.b64decode(v, validate=True)
    if isinstance(col.type, DateTime):
        return datetime.fromisoformat(v)
    if isinstance(col.type, Date):
        return date.fromisoformat(v)
    return v


# ------------------------------------------------------------------------------------------------------------------ conteo y respaldo
def contar(conn) -> dict[str, int]:
    """Filas de cada tabla del sistema que existe en la base."""
    insp = inspect(conn)
    return {t.name: conn.execute(select(func.count()).select_from(t)).scalar_one() for t in tablas() if insp.has_table(t.name)}


def generar_zip(conn) -> bytes:
    """El respaldo completo en un ZIP (solo lee la base)."""
    insp = inspect(conn)
    salida, resumen = io.BytesIO(), {}
    with zipfile.ZipFile(salida, "w", zipfile.ZIP_DEFLATED) as z:
        for t in tablas():
            if not insp.has_table(t.name):
                continue
            existentes = {c["name"] for c in insp.get_columns(t.name)}
            cols = [c for c in t.columns if c.name in existentes]
            buf, n = io.StringIO(), 0
            for fila in conn.execute(select(*cols)).mappings():
                buf.write(json.dumps({c.name: a_json(c, fila[c.name]) for c in cols}, ensure_ascii=False) + "\n")
                n += 1
            z.writestr(f"{t.name}.jsonl", buf.getvalue())
            resumen[t.name] = n
        z.writestr("_resumen.json", json.dumps({"formato": FORMATO, "creado": datetime.now().isoformat(timespec="seconds"), "filas": resumen}, indent=1))
    return salida.getvalue()


# ------------------------------------------------------------------------------------------------------------------ leer un ZIP que viene de afuera
def leer_zip(datos: bytes) -> dict:
    """Valida el ZIP y devuelve {"formato", "creado", "filas": {tabla: n}, "desconocidas": [...], "lineas": {tabla: [texto, ...]}} (sin tocar la base)."""
    if not datos or len(datos) > MAX_ZIP:
        raise RespaldoInvalido("El archivo está vacío o pesa más de 60 MB.")
    try:
        z = zipfile.ZipFile(io.BytesIO(datos))
    except zipfile.BadZipFile:
        raise RespaldoInvalido("El archivo no es un ZIP válido.") from None
    infos = [i for i in z.infolist() if not i.is_dir()]
    if len(infos) > MAX_ARCHIVOS or sum(i.file_size for i in infos) > MAX_TOTAL:
        raise RespaldoInvalido("El ZIP trae demasiados archivos o pesa demasiado descomprimido.")
    nombres = {i.filename for i in infos}
    if "_resumen.json" not in nombres:
        raise RespaldoInvalido("No es un respaldo de este sistema (falta el resumen).")
    try:
        resumen = json.loads(z.read("_resumen.json"))
        formato = int(resumen.get("formato", 1))
        filas_resumen = {str(k): int(v) for k, v in dict(resumen.get("filas") or {}).items()}
    except (ValueError, TypeError, AttributeError):
        raise RespaldoInvalido("El resumen del respaldo está dañado.") from None
    if formato > FORMATO:
        raise RespaldoInvalido("Este respaldo lo hizo una versión más nueva del sistema: actualizá el sistema antes de cargarlo.")
    conocidas = {t.name for t in tablas()}
    lineas, desconocidas = {}, []
    for n in sorted(nombres - {"_resumen.json"}):
        if not NOMBRE_ARCHIVO.match(n):
            raise RespaldoInvalido(f"El ZIP trae un archivo que no corresponde a un respaldo: «{n[:60]}».")
        tabla = n[:-len(".jsonl")]
        if tabla not in conocidas:
            desconocidas.append(tabla)
            continue
        lineas[tabla] = [l for l in z.read(n).decode("utf-8").splitlines() if l.strip()]
    for tabla, n in filas_resumen.items():
        if tabla in lineas and len(lineas[tabla]) != n:
            raise RespaldoInvalido(f"El respaldo está incompleto o dañado: «{tabla}» dice tener {n} filas y trae {len(lineas[tabla])}.")
    return {"formato": formato, "creado": str(resumen.get("creado") or ""), "filas": {t: len(l) for t, l in lineas.items()}, "desconocidas": desconocidas, "lineas": lineas}


def previsualizar(conn, info: dict) -> dict:
    """Que cambia si se carga ese respaldo: por tabla, filas en el ZIP y filas hoy; mas los avisos."""
    hoy = contar(conn)
    filas = [{"tabla": t.name, "zip": info["filas"].get(t.name), "hoy": hoy.get(t.name, 0)} for t in tablas() if t.name in hoy or t.name in info["filas"]]
    for f in filas:
        f["igual"] = f["zip"] == f["hoy"]
    avisos = []
    if info["desconocidas"]:
        avisos.append("El ZIP trae tablas que este sistema no conoce y NO se cargan: " + ", ".join(info["desconocidas"]) + ".")
    faltan = [f["tabla"] for f in filas if f["zip"] is None and f["hoy"]]
    if faltan:
        avisos.append("Estas tablas tienen datos hoy pero no vienen en el ZIP y quedan como están: " + ", ".join(faltan) + ".")
    return {"filas": filas, "avisos": avisos, "total_zip": sum(info["filas"].values()), "total_hoy": sum(hoy.values()), "creado": info["creado"]}


# ------------------------------------------------------------------------------------------------------------------ cargar
def ajustar_secuencias(conn) -> None:
    """Postgres: que el proximo id nuevo siga despues del ultimo cargado (si no, el primer alta daria error de clave repetida)."""
    if conn.dialect.name != "postgresql":
        return
    for t in tablas():
        pk = list(t.primary_key.columns)
        if len(pk) == 1 and pk[0].name == "id":
            conn.execute(text(f"SELECT setval(pg_get_serial_sequence('{t.name}', 'id'), COALESCE((SELECT MAX(id) FROM {t.name}), 1), (SELECT MAX(id) FROM {t.name}) IS NOT NULL)"))


def restaurar(conn, datos: bytes) -> dict[str, int]:
    """Reemplaza el contenido de las tablas que vienen en el ZIP. Devuelve {tabla: filas cargadas}. Lanza RespaldoInvalido si algo no cierra:
    quien llama tiene que deshacer la transaccion (rollback) y no se cambia nada."""
    info = leer_zip(datos)
    insp = inspect(conn)
    presentes = [t for t in tablas() if t.name in info["lineas"] and insp.has_table(t.name)]
    if not presentes:
        raise RespaldoInvalido("El ZIP no trae ninguna tabla del sistema.")
    try:
        for t in reversed(presentes):  # primero las que dependen de otras
            conn.execute(t.delete())
        cargadas = {}
        for t in presentes:
            existentes = {c["name"] for c in insp.get_columns(t.name)}
            cols = {c.name: c for c in t.columns if c.name in existentes}
            lote, n = [], 0
            for linea in info["lineas"][t.name]:
                fila = json.loads(linea)
                lote.append({k: de_json(cols[k], v) for k, v in fila.items() if k in cols})
                if len(lote) >= LOTE:
                    conn.execute(t.insert(), lote); n += len(lote); lote = []
            if lote:
                conn.execute(t.insert(), lote); n += len(lote)
            cargadas[t.name] = n
        ajustar_secuencias(conn)
    except RespaldoInvalido:
        raise
    except Exception as e:  # cualquier error de datos o de la base: se informa y quien llama deshace todo
        raise RespaldoInvalido(f"No se pudo cargar el respaldo ({type(e).__name__}). No se cambió nada.") from e
    for t in presentes:
        hay = conn.execute(select(func.count()).select_from(t)).scalar_one()
        if hay != info["filas"][t.name]:
            raise RespaldoInvalido(f"Al verificar, «{t.name}» quedó con {hay} filas y el respaldo trae {info['filas'][t.name]}. No se cambió nada.")
    return cargadas
