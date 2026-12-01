"""Copia, respalda y compara la base de datos COMPLETA del sistema (todas las tablas), para mudarlo a otra cuenta sin perder nada.

Importante: NO usar scripts/migrate_to_postgres.py para esto: es el de la primera migracion y solo conoce 13 tablas de entonces. Este toma las tablas
directamente del sistema, asi que copia todas las que existan hoy (clientes, formulas, tarifas, proformas, serenos con sus firmas, vouchers, etc.).

Nunca modifica la base de origen: solo la lee. El destino sí se vacía antes de copiar (hay que pedirlo con --reemplazar), porque un servicio recién
creado ya arranca con datos de ejemplo que se pisarían.

Uso (desde la carpeta del proyecto, con el entorno virtual activado). ORIGEN y DESTINO son la «External Database URL» de Render
(postgresql://usuario:clave@host/base) o un archivo .db de SQLite:

    python scripts/copiar_base.py respaldar  ORIGEN  respaldo.zip         # copia de seguridad en un archivo (no toca nada)
    python scripts/copiar_base.py copiar     ORIGEN  DESTINO --reemplazar # pasa todo de una base a otra y despues verifica
    python scripts/copiar_base.py comparar   ORIGEN  DESTINO              # verifica que sean iguales (tabla por tabla, fila por fila)
    python scripts/copiar_base.py restaurar  respaldo.zip  DESTINO --reemplazar
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import io
import json
import sys
import zipfile
from datetime import date, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import DateTime, Date, LargeBinary, Numeric, create_engine, func, inspect, select, text  # noqa: E402

from app import models  # noqa: E402,F401  (registra todas las tablas)
from app.database import Base  # noqa: E402

LOTE = 500


def engine_de(url: str):
    """Acepta la URL de Render (postgres://..., postgresql://...), una URL de SQLAlchemy o la ruta de un archivo .db."""
    if url.startswith("postgres://"):
        url = "postgresql+psycopg://" + url[len("postgres://"):]
    elif url.startswith("postgresql://"):
        url = "postgresql+psycopg://" + url[len("postgresql://"):]
    elif "://" not in url:
        url = "sqlite:///" + Path(url).resolve().as_posix()
    kw = {"connect_args": {"check_same_thread": False}} if url.startswith("sqlite") else {}
    return create_engine(url, **kw)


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
        return base64.b64decode(v)
    if isinstance(col.type, DateTime):
        return datetime.fromisoformat(v)
    if isinstance(col.type, Date):
        return date.fromisoformat(v)
    return v


def _canon(v) -> str:
    """Forma canonica de un valor para comparar bases de distinto motor (SQLite / Postgres)."""
    if v is None:
        return "~"
    if isinstance(v, bool):
        return "1" if v else "0"
    if isinstance(v, (bytes, bytearray, memoryview)):
        return "b:" + hashlib.sha1(bytes(v)).hexdigest()
    if isinstance(v, datetime):
        return v.replace(tzinfo=None).isoformat(sep=" ")
    if isinstance(v, float):
        return repr(round(v, 9))
    return str(v)


def huella(conn, t) -> tuple[int, str]:
    """(cantidad de filas, firma del contenido) de una tabla: ordenada por clave primaria para que no dependa del orden en que se lean."""
    pk = list(t.primary_key.columns) or list(t.columns)
    h, n = hashlib.sha256(), 0
    for fila in conn.execute(select(t).order_by(*pk)):
        h.update("|".join(_canon(v) for v in fila).encode() + b"\n")
        n += 1
    return n, h.hexdigest()


# ------------------------------------------------------------------------------------------------------------------ lectura y escritura
def contar(engine) -> dict[str, int]:
    with engine.connect() as c:
        return {t.name: c.execute(select(func.count()).select_from(t)).scalar_one() for t in tablas() if inspect(engine).has_table(t.name)}


def tablas_desconocidas(engine) -> list[str]:
    """Tablas que existen en la base pero que el sistema no conoce: no se copiarian. Se avisa para no perder nada sin darse cuenta."""
    conocidas = {t.name for t in tablas()}
    return sorted(n for n in inspect(engine).get_table_names() if n not in conocidas)


def filas_de_base(engine, t):
    cols = [c.name for c in t.columns]
    existentes = {c["name"] for c in inspect(engine).get_columns(t.name)} if inspect(engine).has_table(t.name) else set()
    usar = [c for c in cols if c in existentes]
    with engine.connect() as c:
        for fila in c.execute(select(*[t.c[x] for x in usar])).mappings():
            yield dict(fila)


def escribir(engine, t, filas) -> int:
    n, lote = 0, []
    with engine.begin() as c:
        for f in filas:
            lote.append(f)
            if len(lote) >= LOTE:
                c.execute(t.insert(), lote); n += len(lote); lote = []
        if lote:
            c.execute(t.insert(), lote); n += len(lote)
    return n


def preparar_destino(engine, reemplazar: bool) -> None:
    Base.metadata.create_all(engine)
    con_datos = {k: v for k, v in contar(engine).items() if v}
    if con_datos and not reemplazar:
        print("El destino ya tiene datos (" + ", ".join(f"{k}: {v}" for k, v in list(con_datos.items())[:6]) + "…).")
        print("Se vacía antes de copiar. Si es lo que querés, repetí el comando agregando --reemplazar.")
        sys.exit(2)
    with engine.begin() as c:
        for t in reversed(tablas()):
            c.execute(t.delete())


def ajustar_secuencias(engine) -> None:
    """Postgres: que el proximo id nuevo siga despues del ultimo copiado (si no, el primer alta daria error de clave repetida)."""
    if engine.dialect.name != "postgresql":
        return
    with engine.begin() as c:
        for t in tablas():
            pk = list(t.primary_key.columns)
            if len(pk) == 1 and pk[0].name == "id":
                c.execute(text(f"SELECT setval(pg_get_serial_sequence('{t.name}', 'id'), COALESCE((SELECT MAX(id) FROM {t.name}), 1), (SELECT MAX(id) FROM {t.name}) IS NOT NULL)"))


def comparar_bases(origen, destino) -> bool:
    desconocidas = tablas_desconocidas(origen)
    if desconocidas:
        print("ATENCIÓN: el origen tiene tablas que el sistema no conoce y NO se copian:", ", ".join(desconocidas))
    todo_bien = not desconocidas
    print(f"\n{'tabla':34s} {'origen':>8s} {'destino':>8s}  resultado")
    with origen.connect() as co, destino.connect() as cd:
        for t in tablas():
            if not inspect(origen).has_table(t.name):
                continue
            a, b = huella(co, t), huella(cd, t) if inspect(destino).has_table(t.name) else (0, "")
            bien = a == b
            todo_bien &= bien
            print(f"{t.name:34s} {a[0]:8d} {b[0]:8d}  {'IGUAL' if bien else '*** DIFERENTE ***'}")
    print("\n" + ("TODO IGUAL: la copia es idéntica al origen." if todo_bien else "HAY DIFERENCIAS: no des por buena la copia hasta revisarlas."))
    return todo_bien


# ------------------------------------------------------------------------------------------------------------------ comandos
def cmd_respaldar(origen_url: str, archivo: str) -> int:
    origen = engine_de(origen_url)
    desconocidas = tablas_desconocidas(origen)
    if desconocidas:
        print("ATENCIÓN: el origen tiene tablas que el sistema no conoce y NO entran en el respaldo:", ", ".join(desconocidas))
    resumen = {}
    with zipfile.ZipFile(archivo, "w", zipfile.ZIP_DEFLATED) as z:
        for t in tablas():
            if not inspect(origen).has_table(t.name):
                continue
            buf, n = io.StringIO(), 0
            for f in filas_de_base(origen, t):
                buf.write(json.dumps({c: a_json(t.c[c], v) for c, v in f.items()}, ensure_ascii=False) + "\n"); n += 1
            z.writestr(f"{t.name}.jsonl", buf.getvalue())
            resumen[t.name] = n
            print(f"  {t.name}: {n} fila(s)")
        z.writestr("_resumen.json", json.dumps({"creado": datetime.now().isoformat(timespec="seconds"), "filas": resumen}, indent=1))
    print(f"\nRespaldo guardado en {archivo}. Guardalo en un lugar seguro: tiene todos los datos (incluidas las firmas).")
    return 0


def cmd_copiar(origen_url: str, destino_url: str, reemplazar: bool) -> int:
    origen, destino = engine_de(origen_url), engine_de(destino_url)
    if origen.url == destino.url:
        print("El origen y el destino son la misma base: no hay nada que copiar."); return 1
    preparar_destino(destino, reemplazar)
    for t in tablas():
        if not inspect(origen).has_table(t.name):
            continue
        n = escribir(destino, t, filas_de_base(origen, t))
        print(f"  {t.name}: {n} fila(s) copiada(s)")
    ajustar_secuencias(destino)
    print("\nVerificando la copia contra el origen…")
    return 0 if comparar_bases(origen, destino) else 3


def cmd_restaurar(archivo: str, destino_url: str, reemplazar: bool) -> int:
    destino = engine_de(destino_url)
    preparar_destino(destino, reemplazar)
    with zipfile.ZipFile(archivo) as z:
        nombres = set(z.namelist())
        for t in tablas():
            if f"{t.name}.jsonl" not in nombres:
                continue
            cols = {c["name"] for c in inspect(destino).get_columns(t.name)}
            filas = ({c: de_json(t.c[c], v) for c, v in json.loads(linea).items() if c in cols} for linea in z.read(f"{t.name}.jsonl").decode().splitlines() if linea.strip())
            print(f"  {t.name}: {escribir(destino, t, filas)} fila(s) restaurada(s)")
        esperado = json.loads(z.read("_resumen.json"))["filas"] if "_resumen.json" in nombres else {}
    ajustar_secuencias(destino)
    real = contar(destino)
    mal = {k: (v, real.get(k)) for k, v in esperado.items() if real.get(k) != v}
    print("\n" + ("Restaurado: las cantidades de filas coinciden con el respaldo." if not mal else f"HAY DIFERENCIAS en las cantidades (respaldo, base): {mal}"))
    return 0 if not mal else 3


def main() -> int:
    p = argparse.ArgumentParser(description="Copia, respalda y compara la base de datos completa del sistema.")
    sub = p.add_subparsers(dest="cmd", required=True)
    for nombre in ("copiar", "comparar"):
        s = sub.add_parser(nombre); s.add_argument("origen"); s.add_argument("destino")
        if nombre == "copiar":
            s.add_argument("--reemplazar", action="store_true", help="vaciar el destino antes de copiar")
    s = sub.add_parser("respaldar"); s.add_argument("origen"); s.add_argument("archivo")
    s = sub.add_parser("restaurar"); s.add_argument("archivo"); s.add_argument("destino"); s.add_argument("--reemplazar", action="store_true")
    a = p.parse_args()
    if a.cmd == "respaldar":
        return cmd_respaldar(a.origen, a.archivo)
    if a.cmd == "copiar":
        return cmd_copiar(a.origen, a.destino, a.reemplazar)
    if a.cmd == "restaurar":
        return cmd_restaurar(a.archivo, a.destino, a.reemplazar)
    return 0 if comparar_bases(engine_de(a.origen), engine_de(a.destino)) else 3


if __name__ == "__main__":
    sys.exit(main())
