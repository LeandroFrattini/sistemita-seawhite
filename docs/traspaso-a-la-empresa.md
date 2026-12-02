# Traspaso del sistema a la cuenta de la empresa

Objetivo: que el sistema (código + servicio + base de datos) quede en cuentas **de la empresa**, idéntico al actual y **sin perder ningún dato**
(clientes, fórmulas, tarifas, proformas, serenos con sus firmas, vouchers, historial, usuarios).

Render no permite transferir un servicio entre cuentas: se crea uno nuevo en la cuenta de la empresa y se copia la base. El original **no se toca**
hasta verificar que la copia es idéntica.

## 1. Cuentas que tiene que tener la empresa
- Una **organización de GitHub** (repositorio privado).
- Un **workspace de Render** con la tarjeta de la empresa y, por lo menos, dos personas de la empresa con acceso.

## 2. El código
El repositorio original **queda en la cuenta de quien desarrolla** (no se transfiere). La empresa crea en su organización un repositorio **nuevo, vacío y
privado**, invita a quien desarrolla como colaborador con permiso de escritura, y desde la PC del proyecto se sube una copia (con todo el historial):

    git remote add empresa https://github.com/ORGANIZACION/NOMBRE.git
    git push empresa master

Desde ahí son **dos repositorios independientes**. Para que la empresa reciba una mejora hay que subirla a propósito con `git push empresa master` (su
servicio se actualiza solo); si la empresa cambia algo directamente en su repositorio, traerlo antes con `git pull empresa master`. Entregar **solo este
proyecto** (Sea White). El historial lleva el nombre y el mail de quien desarrolla (se revisó que no haya claves ni contraseñas guardadas).

## 3. El servicio nuevo
En el Render de la empresa: New → **Blueprint** → elegir el repositorio. `render.yaml` crea el servicio web y la base Postgres con la misma
configuración. Todavía no se le da el link a nadie.

Variables de entorno:
- **`SECRET_KEY`**: copiar el valor del servicio actual (Environment) al nuevo. Si queda uno distinto se rompen las sesiones y el **doble factor (2FA)**
  de los usuarios (los códigos se descifran con esa clave).
- Las que se hayan agregado a mano en el panel y no estén en `render.yaml` (por ejemplo `MFA_ENABLED`, `MAIL_FROM_ADDRESS`).
- `BOOTSTRAP_ADMIN_PASSWORD` se genera nueva; con los datos copiados deja de importar (los usuarios ya existen).

## 4. La base de datos (lo importante)
**Camino simple (recomendado): el botón de Administración → Respaldo de la base** (solo administradores generales, con la contraseña puesta hace poco):
1. En el sistema actual: **Descargar respaldo ahora** → un ZIP con todas las tablas (anotar «Hoy hay N filas en M tablas»).
2. En el sistema nuevo (entrando con el usuario inicial): **Cargar la base de datos** → elegir el ZIP → **Ver qué cambiaría** → tildar que se descargó el respaldo
   actual, escribir **CARGAR** y confirmar. Es **todo o nada**: si algo falla no se cambia nada. Después se entra con los usuarios del respaldo.
3. Comprobar que el sistema nuevo muestra el mismo «N filas en M tablas».
No hace falta instalar nada ni conocer la dirección ni la contraseña de la base.

**Plan B: el script.** `scripts/copiar_base.py` copia **todas** las tablas (no usar `migrate_to_postgres.py`: es el de la primera migración y solo conoce 13 tablas).
Solo **lee** la base de origen. Necesita la *External Database URL* de cada base (Render → la base → Connect). Si no conecta, revisar *Access Control*
de la base en Render.

Desde la carpeta del proyecto, con el entorno virtual activado (`.venv\Scripts\activate`):

1. **Respaldo** de la base actual, en un archivo, antes de hacer nada (conviene guardarlo en un lugar de la empresa; tiene datos personales y firmas):
   `python scripts/copiar_base.py respaldar "URL_BASE_ACTUAL" respaldo-AAAA-MM-DD.zip`
   (Atajo: doble clic en `scripts\respaldar_base.bat`: pide la URL, guarda `C:\Respaldos\respaldo-FECHA.zip` y no toca la base. Los respaldos van **fuera** de la carpeta del proyecto y nunca al repositorio.)
2. **Ensayo** (se puede repetir las veces que haga falta, sin afectar a nadie): copiar a la base nueva y mirar la verificación.
   `python scripts/copiar_base.py copiar "URL_BASE_ACTUAL" "URL_BASE_NUEVA" --reemplazar`
   Al terminar compara tabla por tabla y fila por fila, y tiene que decir **«TODO IGUAL»**. Si algo dice DIFERENTE, no se sigue.
3. Entrar al servicio nuevo con una cuenta de prueba, abrir una proforma vieja y bajar un Excel de serenos con firma.

## 5. El día del cambio (fuera de horario)
1. Avisar que no se cargue nada y **suspender el servicio viejo** (que nadie escriba mientras se copia).
2. Repetir el respaldo y el `copiar … --reemplazar` (queda la base nueva con los últimos datos) y la verificación **«TODO IGUAL»**.
3. Confirmar que el `SECRET_KEY` y las variables estén en el servicio nuevo, y probar: entrar, proformar, bajar un Excel.
4. Avisar la **dirección nueva** (la `onrender.com` cambia) y que vuelvan a entrar. Si hay dominio propio, apuntarlo al servicio nuevo.
5. Dejar el servicio y la base viejos **suspendidos unas dos semanas** por si hay que volver atrás; recién después borrarlos.
6. Retirar los accesos personales que ya no corresponda.

## 6. Para que no quede colgado
- Al menos **dos administradores** del sistema, con 2FA.
- **Respaldos periódicos**: correr el paso 1 una vez por semana (o programarlo) y guardar el archivo en un lugar de la empresa. Revisar además qué respaldo incluye el plan de la base de Render.
- `python scripts/copiar_base.py restaurar respaldo.zip "URL_BASE" --reemplazar` vuelve todo a la fecha del respaldo (vacía la base antes: usar con cuidado).
- Documentación funcional: `docs/proformador-final.md`.

## Comandos de referencia
- `respaldar ORIGEN archivo.zip` · `copiar ORIGEN DESTINO --reemplazar` · `comparar ORIGEN DESTINO` · `restaurar archivo.zip DESTINO --reemplazar`
- ORIGEN y DESTINO: URL de Postgres (`postgresql://usuario:clave@host/base`) o archivo `.db` de SQLite.
- Probado con bases SQLite (copia, verificación, detección de diferencias incluidas las firmas, respaldo y restauración). La parte propia de Postgres
  (ajuste de los contadores de id al terminar) se prueba recién con la base real: por eso el ensayo del paso 4 es obligatorio.
