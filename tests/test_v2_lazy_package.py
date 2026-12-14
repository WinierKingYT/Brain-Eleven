"""B25: `brain_eleven.vault` loads names on first use; the hook launcher no longer pulls in every module."""

from __future__ import annotations

import importlib
from pathlib import Path
import subprocess
import sys
import types

import brain_eleven.vault as vault

ROOT = Path(__file__).resolve().parents[1]


def _fresh(code: str) -> str:
    out = subprocess.run(
        [sys.executable, "-I", "-c", f"import sys; sys.path.insert(0, {str(ROOT)!r})\n{code}"],
        capture_output=True,
        text=True,
        check=True,
    )
    return out.stdout.strip()


def test_b25_every_public_name_is_the_submodule_object():
    for name in vault.__all__:
        module = importlib.import_module(f"brain_eleven.vault.{vault._EXPORTS[name]}")
        assert getattr(vault, name) is getattr(module, name), name
    ns: dict = {}
    exec("from brain_eleven.vault import *", ns)
    ns.pop("__builtins__")
    assert set(ns) == set(vault.__all__)
    assert set(vault.__all__) <= set(dir(vault))


def test_b25_unknown_name_still_raises():
    try:
        vault.no_such_name  # noqa: B018
    except AttributeError:
        return
    raise AssertionError("AttributeError expected")


def test_b25_doctor_and_init_vault_stay_functions_after_submodule_import():
    out = _fresh(
        "import brain_eleven.vault.doctor, brain_eleven.vault.init_vault\n"
        "from brain_eleven.vault import doctor, init_vault\n"
        "import types\n"
        "print(callable(doctor) and not isinstance(doctor, types.ModuleType),"
        " callable(init_vault) and not isinstance(init_vault, types.ModuleType))"
    )
    assert out == "True True"
    assert not isinstance(vault.doctor, types.ModuleType)


def test_b25_launcher_loads_only_what_hooks_need():
    out = _fresh(
        "import brain_eleven.runtime.launcher\n"
        "mods = ['brain_eleven.vault.doctor', 'brain_eleven.vault.compilations', 'brain_eleven.vault.mining',"
        " 'brain_eleven.vault.dream', 'urllib.request']\n"
        "print([m for m in mods if m in sys.modules])"
    )
    assert out == "[]"
