"""New view frames show the model's own dimensions and texts; frames saved
before keep what they had (0.6.5)."""
from core.composition import Composicion, MarcoVista


def test_a_new_frame_shows_the_models_annotations():
    assert MarcoVista().annotations is True


def test_a_saved_frame_keeps_its_choice():
    c = Composicion()
    c.frames = [MarcoVista(annotations=False), MarcoVista(annotations=True)]
    back = Composicion.from_dict(c.to_dict())
    assert [f.annotations for f in back.frames] == [False, True]


def test_a_frame_saved_without_the_key_loads_off():
    d = Composicion().to_dict()
    rec = MarcoVista().__dict__.copy()
    rec.pop("annotations")
    d["frames"] = [rec]
    back = Composicion.from_dict(d)
    assert back.frames[0].annotations is False
