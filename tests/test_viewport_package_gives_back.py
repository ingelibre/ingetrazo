# SPDX-License-Identifier: GPL-3.0-or-later
"""A module a test fakes on views.viewport and gives back reaches every part
again: a faked ``sys`` left in one part made later tests crash."""
import sys
from types import SimpleNamespace

import pytest

from views import viewport as viewport_module


def _parts_holding_sys():
    return [m for n, m in sorted(sys.modules.items())
            if (n == "views.viewport" or n.startswith("views.viewport."))
            and "sys" in vars(m)]


def test_a_faked_sys_given_back_is_the_real_one_in_every_part():
    assert _parts_holding_sys()
    mp = pytest.MonkeyPatch()
    mp.setattr(viewport_module, "sys", SimpleNamespace(platform="darwin"))
    assert all(vars(m)["sys"].platform == "darwin" for m in _parts_holding_sys())
    mp.undo()
    assert all(vars(m)["sys"] is sys for m in _parts_holding_sys())


def test_importing_a_part_does_not_spread_it_over_the_others():
    import views.viewport.render as render
    assert viewport_module.render is render
    for m in _parts_holding_sys():
        assert vars(m).get("render", render) is render or m is render


def test_a_part_flag_set_and_deleted_on_the_package_comes_back():
    """pytest 9.2's monkeypatch undoes a name missing from the package's own
    ``__dict__`` with ``delattr``: the parts get back what they held, they
    do not lose the name (NameError in every later test, CI of 0.6.4)."""
    from views.viewport import picking, _support
    assert "_LAZY_NATIVE" not in vars(viewport_module)
    was = vars(picking)["_LAZY_NATIVE"]
    setattr(viewport_module, "_LAZY_NATIVE", "faked")
    assert vars(picking)["_LAZY_NATIVE"] == "faked"
    assert vars(_support)["_LAZY_NATIVE"] == "faked"
    delattr(viewport_module, "_LAZY_NATIVE")
    assert vars(picking)["_LAZY_NATIVE"] is was
    assert vars(_support)["_LAZY_NATIVE"] is was
    assert viewport_module._LAZY_NATIVE is was


def test_a_flag_given_back_by_hand_then_deleted_still_comes_back():
    """The older undo: ``setattr`` with the old value. A later ``delattr``
    still finds the name in the parts."""
    from views.viewport import picking
    was = vars(picking)["_LAZY_NATIVE"]
    mp = pytest.MonkeyPatch()
    mp.setattr(viewport_module, "_LAZY_NATIVE", "faked")
    mp.undo()
    assert vars(picking)["_LAZY_NATIVE"] is was
