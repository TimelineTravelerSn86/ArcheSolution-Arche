"""Ways of reaching into another module that the source audit used to miss."""

import pytest

from arche.audit import audit_source


def project(root, line, exports=""):
    for module in ("caller", "other"):
        package = root / "proj" / module
        package.mkdir(parents=True)
        for name in ("__init__", "protocols", "properties", "service", "helper"):
            (package / f"{name}.py").write_text("")
        api = "from arche.core import Connector\n\n\nclass Api(Connector):\n    pass\n"
        (package / "api.py").write_text(api)
    (root / "proj" / "__init__.py").write_text("")
    (root / "proj" / "other" / "__init__.py").write_text(exports)
    (root / "proj" / "caller" / "service.py").write_text(line + "\n")
    return [f.message for f in audit_source(root / "proj").findings if f.principle == "P1"]


@pytest.mark.parametrize(
    "line",
    [
        "from ..other.service import Thing",
        "from ..other import service",
        "from proj.other import helper",
    ],
)
def test_reaching_into_another_module_is_seen(tmp_path, line):
    assert project(tmp_path, line)


@pytest.mark.parametrize(
    ("line", "exports"),
    [
        ("from ..other.protocols import Thing", ""),
        ("from proj.other import helper", "from proj.other.helper import helper\n"),
        ("from . import helper", ""),
    ],
)
def test_the_public_surface_is_fine(tmp_path, line, exports):
    assert project(tmp_path, line, exports) == []
