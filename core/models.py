"""Modelos de dominio (independientes de dónde se guarden los datos).

Los nombres de campos siguen exactamente las 10 tablas del diseño.
Los campos calculados o "enriquecidos" (título de un producto dentro de una
línea de pedido, ruta de categorías, etc.) se rellenan en la capa de acceso
porque las tablas viven en bases de datos distintas y no hay JOIN entre ellas.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Generic, TypeVar

T = TypeVar("T")

ROLES = ("BUYER", "SELLER", "ADMIN")
ESTATUS_USUARIO = ("ACTIVE", "SUSPENDED")
ESTATUS_PRODUCTO = ("ACTIVE", "INACTIVE")
ESTATUS_PEDIDO = ("PENDING", "PAID", "SHIPPED", "DELIVERED", "CANCELLED")
ESTATUS_PAGO = ("APPROVED", "REJECTED", "REFUNDED")
ESTATUS_CARRITO = ("ACTIVE", "CONVERTED", "ABANDONED")
METODOS_PAGO = ("CARD", "TRANSFER", "PAYPAL", "OXXO")

# Máquina de estados de un pedido
TRANSICIONES_PEDIDO: dict[str, tuple[str, ...]] = {
    "PENDING": ("PAID", "CANCELLED"),
    "PAID": ("SHIPPED", "CANCELLED"),
    "SHIPPED": ("DELIVERED",),
    "DELIVERED": (),
    "CANCELLED": (),
}


@dataclass
class Pagina(Generic[T]):
    """Una página de resultados + cursor opaco para pedir la siguiente."""

    items: list[T] = field(default_factory=list)
    siguiente: str | None = None


# --------------------------------------------------------------------------- MySQL A: usuarios y pagos
@dataclass
class Usuario:
    user_id: int
    email: str
    role: str
    name: str
    last_name: str
    phone: str | None = None
    status: str = "ACTIVE"
    created_at: datetime | None = None

    @property
    def full_name(self) -> str:
        return f"{self.name} {self.last_name}".strip()


@dataclass
class Sesion:
    usuario: Usuario
    token: str | None = None  # solo en modo API


@dataclass
class Pago:
    payment_id: int
    order_id: int
    payment_method: str
    status: str
    amount: Decimal
    transaction_reference: str | None = None
    payment_date: datetime | None = None


# --------------------------------------------------------------------------- DynamoDB: catálogo
@dataclass
class Categoria:
    category_id: str
    name: str
    slug: str
    parent_category_id: str | None = None
    status: str = "ACTIVE"


@dataclass
class Variante:
    variant_id: str
    product_id: str
    sku: str
    price: Decimal
    stock_quantity: int
    attributes: dict[str, str] = field(default_factory=dict)
    status: str = "ACTIVE"


@dataclass
class ProductoResumen:
    """Lo mínimo para pintar una tarjeta del catálogo sin consultar variantes."""

    product_id: str
    title: str
    category_id: str
    seller_id: int
    brand: str = ""
    status: str = "ACTIVE"
    created_at: datetime | None = None
    min_price: Decimal | None = None       # desnormalizado: mínimo de variantes activas
    average_rating: float | None = None  # desnormalizado desde reseñas
    review_count: int = 0
    image_url: str = ""                       # opcional (p. ej. un objeto de S3); vacío = imagen generada


@dataclass
class Producto(ProductoResumen):
    description: str = ""
    specifications: dict[str, str] = field(default_factory=dict)   # ficha técnica (Garantía, Peso…)
    variantes: list[Variante] = field(default_factory=list)
    category_path: list[str] = field(default_factory=list)
    seller_name: str | None = None


@dataclass
class Resena:
    review_id: str
    product_id: str
    user_id: int
    rating: int
    comment: str = ""
    user_name: str = ""
    review_date: datetime | None = None


@dataclass
class Elegibilidad:
    puede: bool
    motivo: str = ""


# --------------------------------------------------------------------------- MySQL B: carritos y pedidos
@dataclass
class LineaCarrito:
    cart_item_id: int
    variant_id: str
    quantity: int
    product_id: str | None = None
    title: str = "(producto no disponible)"
    sku: str = ""
    attributes: dict[str, str] = field(default_factory=dict)
    unit_price: Decimal = Decimal("0")
    stock_disponible: int = 0
    disponible: bool = False

    @property
    def subtotal(self) -> Decimal:
        return self.unit_price * self.quantity


@dataclass
class Carrito:
    cart_id: int
    lineas: list[LineaCarrito] = field(default_factory=list)

    @property
    def total(self) -> Decimal:
        return sum((l.subtotal for l in self.lineas if l.disponible), Decimal("0"))

    @property
    def num_articulos(self) -> int:
        return sum(l.quantity for l in self.lineas)

    @property
    def hay_problemas(self) -> bool:
        return any(not l.disponible or l.quantity > l.stock_disponible for l in self.lineas)


@dataclass
class LineaPedido:
    order_item_id: int
    order_id: int
    variant_id: str
    seller_id: int
    unit_price: Decimal
    quantity: int
    subtotal: Decimal
    product_id: str | None = None
    title: str = "(producto no disponible)"
    sku: str = ""
    attributes: dict[str, str] = field(default_factory=dict)


@dataclass
class Pedido:
    order_id: int
    buyer_id: int
    status: str
    total_amount: Decimal
    shipping_address: str
    order_date: datetime | None = None
    lineas: list[LineaPedido] = field(default_factory=list)
    pagos: list[Pago] = field(default_factory=list)
    buyer_name: str | None = None


@dataclass
class LineaVenta:
    order_item_id: int
    order_id: int
    variant_id: str
    unit_price: Decimal
    quantity: int
    subtotal: Decimal
    order_status: str
    order_date: datetime | None = None
    title: str = "(producto no disponible)"
    sku: str = ""
    attributes: dict[str, str] = field(default_factory=dict)


# --------------------------------------------------------------------------- peticiones / utilidades
@dataclass
class FiltroProductos:
    q: str | None = None
    category_id: str | None = None
    en_cualquier_parte: bool = False  # False: por prefijo (índice); True: Scan con filtro (lento)


@dataclass
class DatosRegistro:
    email: str
    password: str
    name: str
    last_name: str
    phone: str | None = None
    role: str = "BUYER"


@dataclass
class DatosVariante:
    sku: str
    price: Decimal
    stock_quantity: int
    attributes: dict[str, str] = field(default_factory=dict)
    status: str = "ACTIVE"
    variant_id: str | None = None  # None → variante nueva


@dataclass
class DatosProducto:
    title: str
    category_id: str
    description: str = ""
    brand: str = ""
    status: str = "ACTIVE"
    variantes: list[DatosVariante] = field(default_factory=list)
    image_url: str = ""
    specifications: dict[str, str] = field(default_factory=dict)
    seller_id: int | None = None   # solo lo usa el ADMIN al dar de alta a nombre de un vendedor


@dataclass
class EstadoConexion:
    name: str
    tipo: str
    ok: bool
    detalle: str = ""
    latencia_ms: float | None = None
    contiene: str = ""


@dataclass
class Estadisticas:
    usuarios_por_rol: dict[str, int] = field(default_factory=dict)
    pedidos_por_estatus: dict[str, int] = field(default_factory=dict)
    ingresos_aprobados: Decimal = Decimal("0")
    productos_aprox: int = 0
    pagos_por_estatus: dict[str, int] = field(default_factory=dict)
