import os
import sys
import tempfile
from datetime import datetime
from pathlib import Path

_tmp = tempfile.mkdtemp(prefix="obralimpia-test-")
os.environ["DATABASE_URL"] = os.environ.get("PRUEBAS_DATABASE_URL") or f"sqlite:///{_tmp}/prueba.db"
os.environ["OBRALIMPIA_BOTS"] = "0"
os.environ["OBRALIMPIA_MODO"] = "sandbox"
os.environ["ANTHROPIC_API_KEY"] = ""  # las pruebas usan las reglas, no la API
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest  # noqa: E402

from app.core import fijar_ahora  # noqa: E402
from app.db import Base, engine, init_db, session_scope  # noqa: E402


@pytest.fixture()
def db_limpia():
    Base.metadata.drop_all(engine)
    init_db()
    from app import seed

    with session_scope() as db:
        seed.datos_fijos(db)
        seed.datos_demo(db)
    yield
    fijar_ahora(None)


@pytest.fixture()
def cliente(db_limpia):
    from fastapi.testclient import TestClient

    from app import main
    from app.main import app

    main._FALLOS.clear()
    with TestClient(app) as c:
        yield c


def entrar(c, correo="supervisor@obralimpia.com.do", clave="obralimpia2027"):
    r = c.post("/entrar", data={"correo": correo, "clave": clave}, follow_redirects=False)
    assert r.status_code == 303, r.text
    return r


def en(fecha_hora: str):
    fijar_ahora(datetime.fromisoformat(fecha_hora))
