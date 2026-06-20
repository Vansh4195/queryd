#!/usr/bin/env python3
"""Zero-dependency test runner (no pytest required).

The test files are written for pytest, but pytest is optional: this runner
provides a tiny shim for ``@pytest.mark.parametrize``, ``pytest.raises``, and
``pytest.fixture`` so the *same* test modules execute on a clean Python install
with nothing pip-installed. Run it with::

    python run_tests.py

If you do have pytest, ``python -m pytest`` works too and is recommended.
"""

from __future__ import annotations

import importlib.util
import inspect
import os
import sys
import traceback
from contextlib import contextmanager

_ROOT = os.path.dirname(os.path.abspath(__file__))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)


# --------------------------------------------------------------------------- #
# Minimal pytest shim
# --------------------------------------------------------------------------- #
class _Mark:
    @staticmethod
    def parametrize(argnames, argvalues, ids=None):
        names = [a.strip() for a in argnames.split(",")]

        def deco(func):
            cases = []
            for v in argvalues:
                if len(names) == 1:
                    cases.append((v,))
                else:
                    cases.append(tuple(v))
            func._parametrized = (names, cases)
            return func

        return deco


@contextmanager
def _raises(exc_type):
    try:
        yield
    except exc_type:
        return
    except Exception as e:  # noqa: BLE001
        raise AssertionError(
            f"expected {exc_type.__name__}, got {type(e).__name__}: {e}"
        )
    raise AssertionError(f"expected {exc_type.__name__} to be raised")


def _fixture(*dargs, **dkwargs):
    """Mark a function as a fixture (its return value is injected by name)."""

    def deco(func):
        func._is_fixture = True
        return func

    if len(dargs) == 1 and callable(dargs[0]) and not dkwargs:
        return deco(dargs[0])
    return deco


class _PytestModule:
    mark = _Mark()
    raises = staticmethod(_raises)
    fixture = staticmethod(_fixture)


def _pytest_available() -> bool:
    try:
        import pytest  # noqa: F401

        return True
    except ImportError:
        return False


def _install_shim() -> None:
    """Always install the shim.

    This runner is the self-contained, no-pytest path: it collects and drives
    the tests itself. It therefore needs *its own* ``parametrize`` (which tags
    each test with ``_parametrized`` so the cases can be expanded here). Real
    pytest's ``parametrize`` does not set that attribute, so we install the shim
    unconditionally — even when pytest happens to be installed — so that running
    ``python run_tests.py`` behaves identically on every machine.
    """
    sys.modules["pytest"] = _PytestModule()  # type: ignore[assignment]


# --------------------------------------------------------------------------- #
# Runner
# --------------------------------------------------------------------------- #
def _load_module(path: str):
    name = "qtest_" + os.path.splitext(os.path.basename(path))[0]
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _collect_fixtures(mod):
    return {
        name: obj
        for name, obj in inspect.getmembers(mod, inspect.isfunction)
        if getattr(obj, "_is_fixture", False)
    }


def _call(func, fixtures, params: dict):
    sig = inspect.signature(func)
    kwargs = {}
    for pname in sig.parameters:
        if pname in params:
            kwargs[pname] = params[pname]
        elif pname in fixtures:
            kwargs[pname] = fixtures[pname]()  # fresh fixture per test
        else:
            raise RuntimeError(f"cannot resolve argument {pname!r} for {func.__name__}")
    func(**kwargs)


def run() -> int:
    had_pytest = _pytest_available()
    _install_shim()
    test_dir = os.path.join(_ROOT, "tests")
    files = sorted(
        os.path.join(test_dir, f)
        for f in os.listdir(test_dir)
        if f.startswith("test_") and f.endswith(".py")
    )

    passed = 0
    failures = []
    for path in files:
        mod = _load_module(path)
        fixtures = _collect_fixtures(mod)
        funcs = [
            (name, obj)
            for name, obj in inspect.getmembers(mod, inspect.isfunction)
            if name.startswith("test_") and obj.__module__ == mod.__name__
        ]
        for name, func in funcs:
            param_sets = []
            if hasattr(func, "_parametrized"):
                pnames, cases = func._parametrized
                for case in cases:
                    param_sets.append(dict(zip(pnames, case)))
            else:
                param_sets.append({})
            for i, params in enumerate(param_sets):
                label = f"{os.path.basename(path)}::{name}"
                if len(param_sets) > 1:
                    label += f"[{i}]"
                try:
                    _call(func, fixtures, params)
                    passed += 1
                except Exception:  # noqa: BLE001
                    failures.append((label, traceback.format_exc()))

    note = "pytest available (using bundled shim)" if had_pytest else "no pytest (bundled shim)"
    print(f"\n{note} — {passed} passed, {len(failures)} failed")
    for label, tb in failures:
        print("\n" + "=" * 70)
        print("FAILED:", label)
        print(tb)
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(run())
