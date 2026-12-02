#!/usr/bin/env python
"""Crea las 2 bases MySQL (tablas + índices + llaves foráneas + stored procedures) en Amazon RDS.

    python scripts/instalar_bd.py             # ejecuta sql/01_mkt_users.sql y sql/02_mkt_operations.sql
    python scripts/instalar_bd.py --verificar # además lista tablas y SPs instalados

Lee la conexión de cada base del archivo .env (MKT_USERS_* y MKT_OPS_*). Si usas un nombre de base
distinto a mkt_users / mkt_operations, el script lo sustituye en el SQL automáticamente.
Es idempotente: puedes ejecutarlo las veces que quieras (los SP se recrean con DROP + CREATE).
"""
from __future__ import annotations

import re
from pathlib import Path

from _comun import RAIZ, config_desde, parser

import pymysql
from sqlalchemy.engine import make_url

ARCHIVOS = (("usuarios", "mysql_usuarios", "01_mkt_users.sql", "mkt_users"),
            ("operaciones", "mysql_ops", "02_mkt_operations.sql", "mkt_operations"))


def sentencias(sql: str) -> list[str]:
    """Divide un script respetando DELIMITER (como lo hace el cliente mysql / Workbench)."""
    salida, actual, delim = [], [], ";"
    for linea in sql.splitlines():
        m = re.match(r"^\s*DELIMITER\s+(\S+)\s*$", linea, re.I)
        if m:
            delim = m.group(1)
            continue
        if not actual and (not linea.strip() or linea.strip().startswith("--")):
            continue
        actual.append(linea)
        if linea.rstrip().endswith(delim):
            texto = "\n".join(actual).rstrip()
            texto = texto[: -len(delim)].strip()
            if texto:
                salida.append(texto)
            actual = []
    resto = "\n".join(actual).strip()
    if resto:
        salida.append(resto)
    return salida


def conectar(conexion, ssl_ca: str | None):
    url = make_url(conexion.url) if isinstance(conexion.url, str) else conexion.url
    args = dict(host=url.host, port=url.port or 3306, user=url.username, password=url.password or "",
                charset="utf8mb4", autocommit=True, connect_timeout=10)
    if ssl_ca:
        args["ssl"] = {"ca": ssl_ca}
    return pymysql.connect(**args), url.database


def main() -> int:
    ap = parser(__doc__)
    ap.add_argument("--verificar", action="store_true")
    args = ap.parse_args()
    cfg = config_desde(args)

    for etiqueta, atributo, archivo, nombre_original in ARCHIVOS:
        conexion = getattr(cfg, atributo)
        if not conexion.configurada:
            print(f"✘ Falta configurar la base «{etiqueta}» en el .env (MKT_{'USERS' if etiqueta == 'usuarios' else 'OPS'}_HOST …)")
            return 1
        cx, base = conectar(conexion, conexion.ssl_ca)
        sql = (Path(RAIZ) / "sql" / archivo).read_text(encoding="utf-8")
        if base and base != nombre_original:
            sql = sql.replace(f"`{nombre_original}`", f"`{base}`")
        print(f"\n▶ {archivo}  →  {cx.get_host_info()} / {base}")
        with cx.cursor() as cur:
            for s in sentencias(sql):
                cur.execute(s)
                primera = s.splitlines()[0][:90]
                if primera.upper().startswith(("CREATE", "DROP")):
                    print("   ✔", primera)
            if args.verificar:
                cur.execute(f"USE `{base}`")
                cur.execute("SHOW TABLES")
                print("   tablas:", ", ".join(r[0] for r in cur.fetchall()))
                cur.execute("SELECT ROUTINE_NAME FROM information_schema.ROUTINES "
                            "WHERE ROUTINE_SCHEMA = %s AND ROUTINE_TYPE = 'PROCEDURE'", (base,))
                print("   stored procedures:", ", ".join(r[0] for r in cur.fetchall()))
                cur.execute("SELECT CONSTRAINT_NAME, TABLE_NAME, REFERENCED_TABLE_NAME FROM "
                            "information_schema.REFERENTIAL_CONSTRAINTS WHERE CONSTRAINT_SCHEMA = %s", (base,))
                for name, tabla, ref in cur.fetchall():
                    print(f"   FK {name}: {tabla} → {ref}")
        cx.close()
    print("\nListo. Bases, tablas, llaves foráneas y stored procedures instalados.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
