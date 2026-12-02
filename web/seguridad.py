"""Decoradores de acceso por rol."""
from __future__ import annotations

from functools import wraps

from flask import g

from core.errors import ErrorAutenticacion, ErrorPermiso


def requiere_login(fn):
    @wraps(fn)
    def envoltura(*args, **kwargs):
        if not g.get("usuario"):
            raise ErrorAutenticacion("Inicia sesión para continuar.")
        return fn(*args, **kwargs)
    return envoltura


def requiere_rol(*roles: str):
    def decorador(fn):
        @wraps(fn)
        def envoltura(*args, **kwargs):
            u = g.get("usuario")
            if not u:
                raise ErrorAutenticacion("Inicia sesión para continuar.")
            if u.role not in roles:
                raise ErrorPermiso("Tu rol no tiene permiso para entrar a esta sección.")
            return fn(*args, **kwargs)
        return envoltura
    return decorador
