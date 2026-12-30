"""The ``datetime`` platform must not break the package's own ``datetime``.

Loading ``custom_components.omnibattery.datetime`` (the EV departure platform)
makes Python bind the submodule as the package attribute ``datetime``, which
replaces the class imported at the top of ``__init__.py``. Every runtime use of
that bare name then raises ``TypeError: isinstance() arg 2 must be a type``:
the control loop died each cycle and setup failed on restart.
"""
from __future__ import annotations

import ast
import importlib
from pathlib import Path

import custom_components.omnibattery as omnibattery_init
from custom_components.omnibattery import ChargeDischargeController

INIT = Path(omnibattery_init.__file__)


def test_sensor_age_survives_platform_import():
    importlib.import_module("custom_components.omnibattery.datetime")
    assert not isinstance(omnibattery_init.datetime, type)  # the shadow is real

    now = omnibattery_init.dt_util.utcnow()
    assert ChargeDischargeController._sensor_age_seconds(None, now, now) == 0.0


def _annotation_nodes(tree: ast.AST) -> set[int]:
    ids: set[int] = set()
    for node in ast.walk(tree):
        anns = []
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            anns.append(node.returns)
            a = node.args
            anns += [x.annotation for x in a.posonlyargs + a.args + a.kwonlyargs]
            anns += [a.vararg and a.vararg.annotation, a.kwarg and a.kwarg.annotation]
        elif isinstance(node, ast.AnnAssign):
            anns.append(node.annotation)
        for ann in filter(None, anns):
            ids.update(id(n) for n in ast.walk(ann))
    return ids


def _locally_imported(func: ast.AST) -> bool:
    return any(
        isinstance(n, ast.ImportFrom)
        and n.module == "datetime"
        and any((a.asname or a.name) == "datetime" for a in n.names)
        for n in ast.walk(func)
    )


def test_init_never_reads_the_shadowable_name_at_runtime():
    tree = ast.parse(INIT.read_text(encoding="utf-8"))
    skip = _annotation_nodes(tree)
    for func in ast.walk(tree):
        if isinstance(func, (ast.FunctionDef, ast.AsyncFunctionDef)) and _locally_imported(func):
            skip.update(id(n) for n in ast.walk(func))
    offenders = [
        n.lineno
        for n in ast.walk(tree)
        if isinstance(n, ast.Name)
        and n.id == "datetime"
        and isinstance(n.ctx, ast.Load)
        and id(n) not in skip
    ]
    assert offenders == [], f"bare `datetime` read at runtime on lines {offenders}"
