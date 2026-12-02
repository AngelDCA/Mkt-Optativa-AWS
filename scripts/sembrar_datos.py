#!/usr/bin/env python
"""Puebla las bases REALES (AWS) con datos de ejemplo: 17,000 productos con ~42,000 variantes,
41 categorías, 7 cuentas de prueba y ~21 pedidos con pagos y reseñas.

    python scripts/sembrar_datos.py                      # 17,000 productos
    python scripts/sembrar_datos.py --productos 20000
    python scripts/sembrar_datos.py --sin-pedidos        # solo catálogo y cuentas
    python scripts/sembrar_datos.py --si                 # sin pedir confirmación

Requisitos previos (o usa scripts/inicializar_aws.py, que hace todo en orden):
  * tablas de DynamoDB      → python scripts/crear_tablas_dynamodb.py
  * bases MySQL + SPs        → python scripts/instalar_bd.py
Es idempotente: los ids son deterministas (repetirlo sobrescribe, no duplica) y los pedidos de ejemplo
solo se crean si todavía no hay pedidos. Los pedidos se crean A TRAVÉS de los stored procedures.
"""
import time

from _comun import barra, config_desde, parser

import boto3

from core.catalogo.esquema import crear_tablas
from core.demo_data import CUENTAS_DEMO, sembrar_demo
from core.gateways.fabrica import crear_backend_directo


def main() -> int:
    ap = parser(__doc__)
    ap.add_argument("--productos", type=int, default=17_000)
    ap.add_argument("--sin-pedidos", action="store_true")
    ap.add_argument("--semilla", type=int, default=7, help="cambia la semilla para generar otro catálogo")
    ap.add_argument("--sí", "--si", dest="si", action="store_true", help="no pedir confirmación")
    args = ap.parse_args()
    cfg = config_desde(args, modo="directo")

    destino = cfg.dynamo_endpoint or f"AWS DynamoDB ({cfg.aws_region})"
    print(f"Destino del catálogo : {destino}  (prefijo «{cfg.dynamo_prefijo}»)")
    for etiqueta, c in (("MySQL usuarios", cfg.mysql_usuarios), ("MySQL operaciones", cfg.mysql_ops)):
        if not c.configurada:
            print(f"✘ Falta configurar {etiqueta} en el .env (ver .env.example).")
            return 1
        u = c.url if not isinstance(c.url, str) else c.url.split("@")[-1]
        print(f"{etiqueta:<21}: {getattr(u, 'host', u)}/{getattr(u, 'database', '')}")
    if not args.si and input(f"\nSe escribirán ~{args.productos:,} productos y cuentas de prueba. ¿Continuar? [s/N] ").lower() not in ("s", "si", "sí", "y"):
        print("Cancelado.")
        return 0

    t0 = time.time()
    print("\n1/3 Tablas de DynamoDB (si faltan)…")
    crear_tablas(boto3.client("dynamodb", region_name=cfg.aws_region, endpoint_url=cfg.dynamo_endpoint),
                 cfg.dynamo_prefijo)

    backend = crear_backend_directo(cfg)
    gw = backend.gateway()
    if backend.sql.usa_sp and len(backend.sql.procedimientos_instalados()) < 6:
        print("✘ Faltan los stored procedures en MySQL. Ejecuta primero:  python scripts/instalar_bd.py")
        return 1

    con_pedidos = not args.sin_pedidos
    if con_pedidos and sum(gw.sql.contar_pedidos_por_estatus().values()) > 0:
        print("   (ya hay pedidos: no se crean pedidos de ejemplo para no duplicarlos)")
        con_pedidos = False

    print("2/3 Cuentas, catálogo (en paralelo) y pedidos de ejemplo…")
    sembrar_demo(gw, args.productos, barra, rounds=cfg.bcrypt_rounds, semilla=args.semilla, con_pedidos=con_pedidos)

    print("3/3 Verificando…")
    for e in gw.estado_conexiones():
        print(f"   {'✔' if e.ok else '✘'} {e.name}  {e.detalle}")
    print(f"   ✔ Productos en DynamoDB (conteo exacto): {backend.catalogo.contar_productos():,}")
    print(f"\nListo en {time.time() - t0:,.0f} s.")
    print("Cuentas de prueba:")
    for c in CUENTAS_DEMO:
        print(f"   {c.role:<10} {c.email:<24} {c.password}")
    print("\nAbre la app con:  python run.py --modo directo")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
