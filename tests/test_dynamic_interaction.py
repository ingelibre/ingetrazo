# SPDX-License-Identifier: GPL-3.0-or-later
"""Advanced authoring UI integrated with the current dynamic component engine."""
import pytest
from PySide6.QtGui import QMatrix4x4, QVector3D
from PySide6.QtWidgets import QApplication
from core.group import Group
from core.scene import Scene
from core.history import History
from core.dynamic.apply import _merged

_app = QApplication.instance() or QApplication([])

IDENTITY = [1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0, 1]


def data(**attrs):
    return {'skp_dc_import': {'definition_attributes': attrs,
                              'instance_attributes': {}}}


def door(action='ANIMATE("rotation",0,1)'):
    root = Group(name='Door')
    root.xform = QMatrix4x4()
    root.ext = data(_name='Door', _lengthunits='CENTIMETERS')
    moving = Group(name='Opening')
    moving.xform = QMatrix4x4()
    moving.ext = data(_name='Opening', _lengthunits='CENTIMETERS', rotation=0,
                      _rotz_formula='-180-90*rotation', onclick=action,
                      _rotation_units='FLOAT')
    moving.mesh.add_face([QVector3D(0, 0, 0), QVector3D(.9, 0, 0),
                          QVector3D(.9, 0, 2), QVector3D(0, 0, 2)])
    root.adopt([moving])
    return root, moving


class Viewport:
    def __init__(self, root):
        self.scene = Scene()
        self.scene.groups = [root]
        self.scene.select([root])
        self.history = History(self.scene)

    def update(self):
        pass

    def notify_scene_changed(self):
        pass

    def flash_status(self, *args):
        pass


def test_toolbar_interact_uses_the_shared_engine_and_one_undo_step():
    from types import SimpleNamespace
    from PySide6.QtCore import QPointF
    from tools.interact import InteractTool

    root, moving = door()
    vp = Viewport(root)
    vp.pick_face_placement = lambda x, y: (moving.mesh.faces[0], moving)
    ctx = SimpleNamespace(viewport=vp, screen=QPointF(1, 1))
    tool = InteractTool()
    tool.on_click(ctx)
    assert len(vp.history.undo_stack) == 1
    assert _merged(vp.scene.groups[0].children[0])['rotation'] == 1
    assert vp.history.undo()
    assert vp.scene.groups[0] is root
    assert _merged(moving)['rotation'] == 0
    assert vp.history.redo()
    assert _merged(vp.scene.groups[0].children[0])['rotation'] == 1


def test_toolbar_interact_resolves_the_selected_shared_placement():
    from types import SimpleNamespace
    from PySide6.QtCore import QPointF
    from tools.interact import InteractTool

    root, moving = door()
    other, other_moving = door()
    other_moving.mesh = moving.mesh
    vp = Viewport(root)
    vp.scene.groups.append(other)
    proxy = Group(other_moving.mesh)
    vp._proxy_real = {id(proxy): other_moving}
    vp.pick_face_placement = lambda x, y: (proxy.mesh.faces[0], proxy)
    tool = InteractTool()
    tool.on_click(SimpleNamespace(viewport=vp, screen=QPointF(1, 1)))
    assert _merged(vp.scene.groups[0].children[0])['rotation'] == 0
    assert _merged(vp.scene.groups[1].children[0])['rotation'] == 1
    assert len(vp.history.undo_stack) == 1


@pytest.mark.parametrize('which', ['detail', '2'])
def test_toolbar_interact_preserves_upstream_gotoscene(which):
    from types import SimpleNamespace
    from PySide6.QtCore import QPointF
    from tools.interact import InteractTool

    root, moving = door('GOTOSCENE("' + which + '")')
    vp = Viewport(root)
    views = [SimpleNamespace(name='Overview'), SimpleNamespace(name='Detail')]
    vp.scene.saved_views = views
    shown = []
    vp.window = lambda: SimpleNamespace(tray=SimpleNamespace(
        scenes=SimpleNamespace(show_view=shown.append)))
    vp.pick_face_placement = lambda x, y: (moving.mesh.faces[0], moving)
    InteractTool().on_click(SimpleNamespace(viewport=vp, screen=QPointF(1, 1)))
    assert shown == [views[1]]


def test_toolbar_opens_user_options_and_the_attribute_editor(monkeypatch):
    from PySide6.QtWidgets import QDialog
    from PySide6.QtCore import Qt
    from views.main_window import MainWindow

    show = QDialog.show
    def hidden_show(dialog):
        dialog.setAttribute(Qt.WA_DontShowOnScreen, True)
        show(dialog)
    monkeypatch.setattr(QDialog, 'show', hidden_show)
    window = MainWindow(defer_extensions=True)
    root, moving = door()
    root.ext['skp_dc_import']['definition_attributes'].update({
        'width': 90 / 2.54, '_width_access': 'TEXTBOX', '_width_units': 'CENTIMETERS'})
    scene = window.viewport.scene
    scene.clear()
    scene.groups = [root]
    window.viewport.notify_scene_changed()
    scene.select([root])
    try:
        assert len(window.toolbars['dynamic_components'].actions()) == 3
        from views.icons import tool_icon
        from views import theme
        from PySide6.QtGui import QColor
        actions = window.toolbars['dynamic_components'].actions()
        def pixels(icon):
            image = icon.pixmap(24, 24).toImage()
            return bytes(image.constBits())
        assert pixels(actions[1].icon()) == pixels(tool_icon('panel_properties'))
        assert pixels(actions[2].icon()) == pixels(tool_icon('panel_options'))
        before = [pixels(action.icon()) for action in actions]
        monkeypatch.setattr(theme, 'accent_color', lambda *args: QColor(180, 40, 210))
        window._refresh_toolbar_icons()
        assert root in scene.selection, 'selection lost during icon refresh'
        assert all(pixels(action.icon()) != old for action, old in zip(actions, before))
        export_menu = next(action.menu() for action in window.menuBar().actions()
                           if action.menu() and any(a.menu() and a.menu().title() == 'Export'
                                                   for a in action.menu().actions()))
        export_menu = next(a.menu() for a in export_menu.actions()
                           if a.menu() and a.menu().title() == 'Export')
        assert any('SKP' in action.text().upper() for action in export_menu.actions())
        assert root in scene.selection, 'selection lost during export menu inspection'
        window._show_dynamic_options()
        panel = window._dynamic_options_dialog.panel
        assert len(panel.rows) == 1
        from PySide6.QtCore import QEvent
        monkeypatch.setattr(theme, 'accent_color', lambda *args: QColor(30, 160, 90))
        QApplication.sendEvent(panel, QEvent(QEvent.StyleChange))
        assert pixels(panel.interact_btn.icon()) == pixels(tool_icon('interact'))
        panel.rows[0][1].setText('100 cm')
        assert root in scene.selection, 'selection lost while showing options'
        panel.apply_btn.click()
        assert _merged(scene.groups[0])['width'] == pytest.approx(100 / 2.54)
        assert scene.groups[0] in scene.selection, (window.viewport.history.last_error, panel.status.text())
        panel.open_attributes()
        assert panel._attributes is not None
    finally:
        if panel._attributes is not None:
            panel._attributes.close()
        window._dynamic_options_dialog.close()
        window._saved_version = scene.version
        window.close()
