"""Árbol de categorías en memoria (la tabla es pequeña: cientos de filas)."""
from __future__ import annotations

from collections import defaultdict

from .models import Categoria


class ArbolCategorias:
    def __init__(self, categorias: list[Categoria]):
        self.por_id: dict[str, Categoria] = {c.category_id: c for c in categorias}
        self.hijos: dict[str | None, list[Categoria]] = defaultdict(list)
        for c in sorted(categorias, key=lambda c: c.name.lower()):
            padre = c.parent_category_id if c.parent_category_id in self.por_id else None
            self.hijos[padre].append(c)

    def __len__(self) -> int:
        return len(self.por_id)

    def raices(self) -> list[Categoria]:
        return list(self.hijos.get(None, []))

    def hijos_de(self, category_id: str) -> list[Categoria]:
        return list(self.hijos.get(category_id, []))

    def descendientes(self, category_id: str) -> list[str]:
        """Incluye la propia categoría. Protegido contra ciclos."""
        if category_id not in self.por_id:
            return [category_id]
        resultado, visto, pila = [], set(), [category_id]
        while pila:
            actual = pila.pop()
            if actual in visto:
                continue
            visto.add(actual)
            resultado.append(actual)
            pila.extend(h.category_id for h in self.hijos.get(actual, []))
        return resultado

    def ruta(self, category_id: str | None) -> list[Categoria]:
        cadena, visto = [], set()
        while category_id and category_id in self.por_id and category_id not in visto:
            visto.add(category_id)
            cat = self.por_id[category_id]
            cadena.append(cat)
            category_id = cat.parent_category_id
        return list(reversed(cadena))

    def ruta_texto(self, category_id: str | None, sep: str = " › ") -> str:
        return sep.join(c.name for c in self.ruta(category_id)) or "—"

    def name(self, category_id: str | None) -> str:
        cat = self.por_id.get(category_id or "")
        return cat.name if cat else "—"

    def ordenadas_por_ruta(self) -> list[Categoria]:
        """Todas las categorías, recorridas en profundidad (para listas desplegables)."""
        salida: list[Categoria] = []

        def visitar(lista: list[Categoria]):
            for c in lista:
                salida.append(c)
                visitar(self.hijos.get(c.category_id, []))

        visitar(self.raices())
        return salida
