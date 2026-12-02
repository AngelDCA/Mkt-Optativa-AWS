"""Construye los recursos compartidos (conexiones) y un gateway por petición.

Las conexiones (pool de MySQL, cliente de DynamoDB) se crean UNA vez al arrancar Flask.
El gateway —que guarda quién es el usuario de la petición— se crea en CADA petición:
así es imposible que la sesión de un usuario «se quede pegada» para el siguiente.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable

from ..catalogo.base import CatalogoBase
from ..config import Config
from ..precios import ServicioPrecios
from ..relacional.procedimientos import AlmacenSqlSP
from .directo import GatewayDirecto

Progreso = Callable[[str, int, int], None]


@dataclass
class Backend:
    cfg: Config
    catalogo: CatalogoBase
    sql: AlmacenSqlSP
    precios: ServicioPrecios
    etiqueta: str
    bcrypt_rounds: int
    extra: dict = field(default_factory=dict)

    def gateway(self) -> GatewayDirecto:
        return GatewayDirecto(self.catalogo, self.sql, bcrypt_rounds=self.bcrypt_rounds,
                              etiqueta=self.etiqueta, precios=self.precios)


def crear_backend_demo(cfg: Config, progreso: Progreso | None = None) -> Backend:
    from ..catalogo.memoria import CatalogoMemoria
    from ..demo_data import sembrar_demo
    from ..relacional.motores import crear_motores_sqlite_temporales

    motor_usuarios, motor_ops = crear_motores_sqlite_temporales()
    catalogo = CatalogoMemoria()
    backend = Backend(cfg, catalogo, AlmacenSqlSP(motor_usuarios, motor_ops), ServicioPrecios(catalogo),
                      "demo", 4)
    sembrar_demo(backend.gateway(), cfg.demo_productos, progreso, rounds=4)
    return backend


def crear_backend_directo(cfg: Config) -> Backend:
    from ..catalogo.dynamo import CatalogoDynamo
    from ..relacional.motores import crear_motores_mysql

    motor_usuarios, motor_ops = crear_motores_mysql(cfg)
    catalogo = CatalogoDynamo(cfg.aws_region, cfg.dynamo_prefijo, cfg.dynamo_endpoint)
    sql = AlmacenSqlSP(motor_usuarios, motor_ops, usar_procedimientos=cfg.usar_procedimientos)
    precios = ServicioPrecios(catalogo, cfg.lambda_precios, cfg.aws_region, cfg.dynamo_prefijo)
    return Backend(cfg, catalogo, sql, precios, "directo", cfg.bcrypt_rounds)


def crear_backend(cfg: Config, progreso: Progreso | None = None) -> Backend:
    if cfg.modo == "directo":
        return crear_backend_directo(cfg)
    return crear_backend_demo(cfg, progreso)
