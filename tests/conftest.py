import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("AWS_ACCESS_KEY_ID", "testing")
os.environ.setdefault("AWS_SECRET_ACCESS_KEY", "testing")
os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")


@pytest.fixture(scope="session")
def app():
    from core.config import Config
    from web import create_app
    a = create_app(Config(modo="demo", demo_productos=400, secret_key="pruebas"))
    a.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
    return a


@pytest.fixture
def cliente(app):
    return app.test_client()


def entrar(cliente, email, password):
    return cliente.post("/login", data={"email": email, "password": password})
