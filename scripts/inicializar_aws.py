#!/usr/bin/env python
"""TODO en un solo comando, en orden, para dejar AWS listo desde cero:

    python scripts/inicializar_aws.py

  1. Verifica las credenciales del AWS Academy Learner Lab
  2. Crea las 4 tablas de DynamoDB con sus índices (categorias, productos, product_variants, resenas)
  3. Crea las 2 bases MySQL en RDS: tablas, llaves foráneas y los 6 stored procedures
  4. Siembra 17,000 productos (+ ~42,000 variantes), 7 cuentas de prueba y pedidos de ejemplo
  5. Muestra el estado de todas las conexiones

Opciones: --productos 20000 · --sin-pedidos · --si (no preguntar)
"""
import subprocess
import sys
from pathlib import Path

from _comun import parser

AQUI = Path(__file__).resolve().parent


def correr(script: str, *extra: str) -> None:
    print(f"\n{'═' * 70}\n▶ {script} {' '.join(extra)}\n{'═' * 70}")
    r = subprocess.run([sys.executable, str(AQUI / script), *extra])
    if r.returncode != 0:
        print(f"\n✘ {script} terminó con error ({r.returncode}). Corrige lo indicado y vuelve a ejecutar: es seguro repetir.")
        raise SystemExit(r.returncode)


def main() -> int:
    ap = parser(__doc__)
    ap.add_argument("--productos", default="17000")
    ap.add_argument("--sin-pedidos", action="store_true")
    ap.add_argument("--si", action="store_true")
    args = ap.parse_args()
    env = ["--env", args.env] if args.env else []
    import boto3
    try:
        ident = boto3.client("sts").get_caller_identity()
        print(f"✔ Conectado a AWS: cuenta {ident['Account']} ({ident['Arn']})")
    except Exception as exc:  # noqa: BLE001
        print(f"✘ No hay credenciales válidas de AWS: {exc}\n"
              "  → En el Learner Lab: «AWS Details» ▸ «AWS CLI: Show» y copia el bloque a ~/.aws/credentials")
        return 1
    correr("crear_tablas_dynamodb.py", *env)
    correr("instalar_bd.py", "--verificar", *env)
    correr("sembrar_datos.py", "--productos", args.productos, *(["--sin-pedidos"] if args.sin_pedidos else []),
           *(["--si"] if args.si else []), *env)
    correr("probar_conexiones.py", *env)
    print("\n✔ AWS listo. Arranca la web con:  python run.py --modo directo")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
