from pathlib import Path

import pytest


@pytest.fixture
def locked_unlink(monkeypatch):
    """Call it with a file name: Path.unlink then fails for files of that name, as on
    Windows while a scanner holds them."""
    real = Path.unlink

    def lock(name):
        def unlink(self, *a, **kw):
            if self.name == name:
                raise PermissionError("in use")
            return real(self, *a, **kw)

        monkeypatch.setattr(Path, "unlink", unlink)

    return lock
