# Marketplace UTEZ — Flask + AWS

Marketplace multivendedor con **17,000 productos** (≈42,000 variantes), migrado de la app de escritorio
(PySide6) a una **aplicación web en Flask**. Persistencia políglota en AWS:

| Motor | Tablas (nombres en inglés) | Dónde |
|---|---|---|
| **Amazon DynamoDB** | `categories`, `products`, `product_variants`, `reviews` | catálogo masivo |
| **Amazon RDS MySQL · mkt_users** | `users`, `payments` | datos sensibles (antes Oracle) |
| **Amazon RDS MySQL · mkt_operations** | `carts`, `cart_items`, `orders`, `order_items` | transacciones |

Las tablas, columnas, índices, stored procedures, funciones Lambda y valores de estatus están en inglés;
la interfaz web está en español.

**6 stored procedures** (`sql/`), **2 funciones Lambda** + **API Gateway** (`aws/lambdas/`), despliegue en **EC2** (`aws/ec2/`).
La guía completa (instalación, AWS Learner Lab paso a paso, arquitectura y manual de uso) está en el documento entregado
junto con este proyecto.

## Arranque rápido (VS Code, sin AWS)

```bash
python -m venv .venv
.venv\Scripts\activate            # Windows   (macOS/Linux: source .venv/bin/activate)
pip install -r requirements.txt
copy .env.example .env            # (macOS/Linux: cp .env.example .env)
python run.py                     # modo demo → http://127.0.0.1:5000
```

O en VS Code: **Run and Debug ▸ «Marketplace · modo DEMO (sin AWS)»**.

Cuentas de prueba: `admin@demo.com / Admin1234` · `vendedor1@demo.com / Vende1234` · `comprador@demo.com / Compra1234`

## Con AWS (Learner Lab)

1. Copia las credenciales de «AWS Details ▸ AWS CLI» a `~/.aws/credentials`.
2. Crea las instancias RDS MySQL y llena `.env` (`MKT_MODO=directo`, hosts y contraseñas).
3. `python scripts/inicializar_aws.py` → tablas DynamoDB, bases MySQL + SPs y 17,000 productos.
4. `python run.py --modo directo`

## Estructura

```
run.py / wsgi.py        arranque (desarrollo / Gunicorn)
web/                    Flask: vistas (blueprints), plantillas Jinja2, estáticos
core/                   dominio reutilizado del proyecto original: reglas de negocio,
                        catálogo DynamoDB, almacén MySQL, stored procedures, Lambda de precios
sql/                    DDL + stored procedures de las 2 bases MySQL
scripts/                inicializar_aws, instalar_bd, crear_tablas_dynamodb, sembrar_datos, probar_conexiones
aws/lambdas/            mkt_products_api (CRUD REST) · mkt_update_price
aws/postman/            colección para probar el API Gateway
aws/ec2/                user-data, servicio systemd (Gunicorn) y Nginx
tests/                  pytest (pip install -r requirements-dev.txt && pytest)
```
