"""The right-click menu folds entries of one kind into submenus
(``compact_context_menu``): tests look for an entry anywhere in it."""


#: The submenus it makes; an entry's own submenu (Flip Along's axes, a live
#: piece's operation) is not looked into.
KINDS = ("Component", "Modify", "Solid Tools", "Faces", "Edges")


def flat(menu):
    """``menu``'s actions and, after each of its kinds' entry, theirs."""
    from core.i18n import tr
    kinds = {tr(k) for k in KINDS}
    out = []
    for a in menu.actions():
        out.append(a)
        if a.menu() is not None and a.text() in kinds:
            out.extend(a.menu().actions())
    return out


def deep(menu):
    """Every action of ``menu`` and of its submenus, all the way down (the
    menu bar's Edit, Tools and Camera gather their entries by kind too)."""
    out = []
    for a in menu.actions():
        out.append(a)
        if a.menu() is not None:
            out.extend(deep(a.menu()))
    return out


def submenu(menu, title):
    """``menu``'s submenu called ``title`` (already translated)."""
    return next(a.menu() for a in menu.actions()
                if a.menu() is not None and a.text() == title)
