"""Copying a small group's mesh through a transform keeps its hidden edges
(copy, paste, flip and the .skp export all go through it)."""
from PySide6.QtGui import QMatrix4x4, QVector3D

from core.group import transformed_mesh
from core.mesh import Mesh


def test_hidden_and_soft_edges_survive_a_transformed_copy():
    m = Mesh()
    m.add_face([QVector3D(0, 0, 0), QVector3D(1, 0, 0),
                QVector3D(1, 1, 0), QVector3D(0, 1, 0)])
    edges = list(m.edges)
    edges[0].hidden = True
    edges[1].soft = True
    xf = QMatrix4x4()
    xf.translate(5, 0, 0)
    xf.rotate(30, 0, 0, 1)
    out = transformed_mesh(m, xf)
    assert sum(1 for e in out.edges if e.hidden) == 1
    assert sum(1 for e in out.edges if e.soft) == 1
