"""Ejecuta unittest desde la raíz y detecta accesos accidentales incluso si se captura OSError."""
import sys
import unittest
import uuid  # noqa: F401  En Linux con Python 3.8 ejecuta `uname -p` al importarse; debe ocurrir antes del guardián.
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
blocked = []


def guard(event, args):
    if event in ("socket.connect", "socket.sendto", "socket.getaddrinfo", "subprocess.Popen", "os.system"):
        blocked.append(event)
        raise OSError("Operación bloqueada en unittest")


if __name__ == "__main__":
    sys.addaudithook(guard)
    result = unittest.TextTestRunner(verbosity=2).run(unittest.defaultTestLoader.discover("tests"))
    if blocked:
        print("Intentos bloqueados", blocked, file=sys.stderr)
    sys.exit(bool(blocked) or not result.wasSuccessful())
