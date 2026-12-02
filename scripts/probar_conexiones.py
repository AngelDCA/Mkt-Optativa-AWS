#!/usr/bin/env python
"""Comprueba, sin abrir la web, que AWS (credenciales, DynamoDB, Lambda) y las 2 bases MySQL responden.

    python scripts/probar_conexiones.py
"""
from _comun import config_desde, parser

import boto3


def main() -> int:
    ap = parser(__doc__)
    args = ap.parse_args()
    cfg = config_desde(args, modo="directo")
    ok = True
    try:
        ident = boto3.client("sts", region_name=cfg.aws_region).get_caller_identity()
        print(f"✔ Credenciales AWS          cuenta {ident['Account']} · {ident['Arn'].split('/')[-2] if '/' in ident['Arn'] else ident['Arn']}")
    except Exception as exc:  # noqa: BLE001
        print(f"✘ Credenciales AWS          {exc}\n  → Copia las credenciales de «AWS Details» del Learner Lab a ~/.aws/credentials (caducan cada ~4 h).")
        ok = False
    try:
        from core.gateways.fabrica import crear_backend_directo
        backend = crear_backend_directo(cfg)
        for e in backend.gateway().estado_conexiones():
            ms = f"{e.latencia_ms:.0f} ms" if e.latencia_ms is not None else "—"
            print(f"{'✔' if e.ok else '✘'} {e.name:<26} {ms:>8}   {e.detalle}")
            ok &= e.ok
        sps = backend.sql.procedimientos_instalados()
        print(f"{'✔' if len(sps) >= 6 else '✘'} Stored procedures          {len(sps)}: {', '.join(s['name'] for s in sps)}")
        ok &= len(sps) >= 6
    except Exception as exc:  # noqa: BLE001
        print("✘", getattr(exc, "mensaje", None) or exc)
        return 1
    if cfg.lambda_precios:
        try:
            f = boto3.client("lambda", region_name=cfg.aws_region).get_function(FunctionName=cfg.lambda_precios)
            print(f"✔ Lambda {cfg.lambda_precios:<18} {f['Configuration']['Runtime']} · {f['Configuration']['Role'].split('/')[-1]}")
        except Exception as exc:  # noqa: BLE001
            print(f"✘ Lambda {cfg.lambda_precios}: {exc}")
            ok = False
    else:
        print("· Lambda de precios          no configurada (MKT_LAMBDA_PRECIOS vacío): el precio se actualiza localmente")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
