"""Bitácora de «procesos de servidor» ejecutados durante una petición web.

Cada vez que la aplicación ejecuta un stored procedure de MySQL o invoca una función Lambda,
lo anota aquí. La capa web lee la bitácora al terminar la acción y la muestra al usuario
como una leyenda: «Este proceso se ejecutó a través de nuestro stored procedure sp_create_order».

Se usa un ContextVar: cada hilo/petición tiene su propia lista, sin mezclarse con otros usuarios.
"""
from __future__ import annotations

from contextvars import ContextVar
from dataclasses import dataclass


@dataclass(frozen=True)
class Proceso:
    tipo: str          # "SP" (stored procedure MySQL) | "LAMBDA" (AWS Lambda) | "PY" (equivalente local)
    name: str        # sp_crear_pedido, mkt-actualizar-precio…
    base: str          # mkt_operaciones, mkt_usuarios, DynamoDB…
    description: str = ""
    simulado: bool = False   # True: modo demo (se ejecutó la lógica equivalente en Python)


_bitacora: ContextVar[list[Proceso] | None] = ContextVar("mkt_bitacora", default=None)


def iniciar() -> None:
    _bitacora.set([])


def anotar(proceso: Proceso) -> None:
    lista = _bitacora.get()
    if lista is None:
        lista = []
        _bitacora.set(lista)
    if proceso not in lista:
        lista.append(proceso)


def recoger() -> list[Proceso]:
    """Devuelve lo anotado y vacía la bitácora."""
    lista = _bitacora.get() or []
    _bitacora.set([])
    return list(lista)
