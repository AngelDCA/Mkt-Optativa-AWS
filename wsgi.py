"""Punto de entrada para Gunicorn (producción en EC2):

    gunicorn -w 1 --threads 8 -b 127.0.0.1:8000 wsgi:app

Usa 1 worker con varios hilos: en modo demo los datos viven en memoria del proceso.
En modo directo (AWS) puedes subir a -w 2 o más.
"""
from web import create_app

app = create_app()
