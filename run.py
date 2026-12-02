"""Arranca la aplicación en modo desarrollo.

    python run.py                 # usa MKT_MODO del .env (demo por defecto)
    python run.py --modo directo  # AWS: DynamoDB + RDS MySQL
    python run.py --puerto 8080

Luego abre http://127.0.0.1:5000 en el navegador.
"""
import argparse
import logging

from core.config import MODOS, cargar_config
from web import create_app


def main() -> None:
    ap = argparse.ArgumentParser(description="Marketplace (Flask)")
    ap.add_argument("--modo", choices=MODOS)
    ap.add_argument("--puerto", type=int, default=5000)
    ap.add_argument("--host", default="127.0.0.1", help="0.0.0.0 para aceptar conexiones de otras máquinas")
    ap.add_argument("--productos", type=int, help="productos de ejemplo en modo demo (17000 por defecto)")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    cfg = cargar_config(sobrescribir={"modo": args.modo, "demo_productos": args.productos})
    print(f"\n  Modo: {cfg.modo.upper()}  ·  preparando datos y conexiones…")
    app = create_app(cfg)
    print(f"  ✔ Listo:  http://{'127.0.0.1' if args.host == '0.0.0.0' else args.host}:{args.puerto}\n")
    # use_reloader=False: en modo demo evita sembrar los 17,000 productos dos veces
    app.run(host=args.host, port=args.puerto, debug=False, use_reloader=False, threaded=True)


if __name__ == "__main__":
    main()
