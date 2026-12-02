"""Configuración. Prioridad: variables de entorno / archivo .env > valores por defecto.

Los secretos (contraseñas de MySQL, credenciales de AWS, SECRET_KEY de Flask) solo se leen
del entorno o del archivo .env: nunca se escriben en el código ni se guardan desde la web.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field, replace

from dotenv import load_dotenv
from sqlalchemy.engine import URL

MODOS = ("demo", "directo")
DESCRIPCION_MODOS = {
    "demo": "Demostración: 17,000 productos en memoria + SQLite temporal. No necesita AWS ni MySQL.",
    "directo": "AWS: DynamoDB (catálogo) + 2 bases MySQL en Amazon RDS (mkt_users y mkt_operations).",
}


@dataclass
class ConexionMySQL:
    url: URL | str | None = None
    ssl_ca: str | None = None

    @property
    def configurada(self) -> bool:
        return self.url is not None


@dataclass
class Config:
    modo: str = "demo"
    aws_region: str = "us-east-1"
    dynamo_endpoint: str | None = None      # p. ej. http://localhost:8000 (DynamoDB Local)
    dynamo_prefijo: str = ""                # p. ej. "dev_" → dev_productos
    mysql_usuarios: ConexionMySQL = field(default_factory=ConexionMySQL)
    mysql_ops: ConexionMySQL = field(default_factory=ConexionMySQL)
    usar_procedimientos: bool = True        # MySQL: ejecutar los stored procedures (sp_*)
    lambda_precios: str = ""                # nombre de la Lambda que actualiza precios (vacío = local)
    api_gateway_url: str = ""               # URL base del API REST (API Gateway → Lambda), solo diagnóstico
    bcrypt_rounds: int = 12
    demo_productos: int = 17_000
    tamano_pagina: int = 24
    secret_key: str = ""
    cookie_segura: bool = False             # True cuando la app se sirve por HTTPS
    info_tecnica: str = "admin"             # quién ve leyendas de SP/Lambda y notas técnicas: todos | admin | nadie

    def con(self, **cambios) -> "Config":
        return replace(self, **cambios)


def _mysql_desde_entorno(prefijo: str) -> ConexionMySQL:
    """MKT_<PREFIJO>_URL (URL completa de SQLAlchemy) o por partes:
    MKT_<PREFIJO>_HOST / _PORT / _DB / _USER / _PASSWORD / _SSL_CA"""
    env = os.environ
    url_completa = env.get(f"MKT_{prefijo}_URL")
    ssl_ca = env.get(f"MKT_{prefijo}_SSL_CA") or None
    if url_completa:
        return ConexionMySQL(url_completa, ssl_ca)
    host = env.get(f"MKT_{prefijo}_HOST")
    if not host:
        return ConexionMySQL(None, ssl_ca)
    url = URL.create(
        "mysql+pymysql",
        username=env.get(f"MKT_{prefijo}_USER", "admin"),
        password=env.get(f"MKT_{prefijo}_PASSWORD") or None,
        host=host,
        port=int(env.get(f"MKT_{prefijo}_PORT", "3306")),
        database=env.get(f"MKT_{prefijo}_DB", {"USERS": "mkt_users", "OPS": "mkt_operations"}[prefijo]),
        query={"charset": "utf8mb4"},
    )
    return ConexionMySQL(url, ssl_ca)


def _bool(valor: str | None, defecto: bool) -> bool:
    if valor is None or valor == "":
        return defecto
    return valor.strip().lower() in ("1", "true", "si", "sí", "yes", "on")


def cargar_config(archivo_env: str | None = None, sobrescribir: dict | None = None) -> Config:
    load_dotenv(archivo_env, override=False)
    env = os.environ
    cfg = Config(
        modo=env.get("MKT_MODO", "demo").lower(),
        aws_region=env.get("AWS_REGION") or env.get("AWS_DEFAULT_REGION") or "us-east-1",
        dynamo_endpoint=env.get("MKT_DYNAMO_ENDPOINT") or None,
        dynamo_prefijo=env.get("MKT_DYNAMO_PREFIJO", ""),
        mysql_usuarios=_mysql_desde_entorno("USERS"),
        mysql_ops=_mysql_desde_entorno("OPS"),
        usar_procedimientos=_bool(env.get("MKT_USAR_SP"), True),
        lambda_precios=env.get("MKT_LAMBDA_PRECIOS", "").strip(),
        api_gateway_url=env.get("MKT_API_GATEWAY_URL", "").strip().rstrip("/"),
        bcrypt_rounds=int(env.get("MKT_BCRYPT_ROUNDS", "12")),
        demo_productos=int(env.get("MKT_DEMO_PRODUCTOS", "17000")),
        tamano_pagina=int(env.get("MKT_TAMANO_PAGINA", "24")),
        secret_key=env.get("FLASK_SECRET_KEY", ""),
        cookie_segura=_bool(env.get("MKT_COOKIE_SEGURA"), False),
        info_tecnica=(env.get("MKT_INFO_TECNICA") or "admin").strip().lower(),
    )
    if sobrescribir:
        validos = {k: v for k, v in sobrescribir.items() if v not in (None, "")}
        cfg = cfg.con(**validos)
    if cfg.modo not in MODOS:
        cfg = cfg.con(modo="demo")
    return cfg
