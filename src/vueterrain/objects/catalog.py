"""Catalogue d'objets paramétriques -> `SceneObject` (boîtes et cylindres)."""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any

from vueterrain.domain import ObjectShape, SceneObject


@dataclass(frozen=True, slots=True)
class ObjectTemplate:
    """Gabarit paramétrique du catalogue : forme, dimensions par défaut, couleur, note."""

    key: str
    label: str
    shape: ObjectShape
    height: float
    width: float = 0.0
    depth: float = 0.0
    radius: float = 0.0
    color: str = "#8B5A2B"
    note: str = ""

    def make(self, x: float, y: float, id: str | None = None, **overrides: Any) -> SceneObject:
        """Instancie l'objet en (x, y) L93 ; `overrides` remplace tout champ de SceneObject."""
        obj = SceneObject(
            id=id or self.key,
            shape=self.shape,
            x=x,
            y=y,
            height=self.height,
            width=self.width,
            depth=self.depth,
            radius=self.radius,
            color=self.color,
            name=self.label,
        )
        return replace(obj, **overrides) if overrides else obj


# Les formes « ouvertes » (portique) sont représentées par leur boîte englobante : c'est
# l'enveloppe visuelle utilisée par l'analyse d'impact (hypothèse prudente : opaque).
CATALOG: dict[str, ObjectTemplate] = {
    t.key: t
    for t in (
        ObjectTemplate(
            "abri_jardin",
            "Abri de jardin 3×2×2,3 m",
            ObjectShape.BOX,
            2.3,
            3.0,
            2.0,
            color="#8B5A2B",
        ),
        ObjectTemplate("cabane", "Cabane 4×3×3 m", ObjectShape.BOX, 3.0, 4.0, 3.0, color="#A0522D"),
        ObjectTemplate(
            "poteau", "Poteau Ø0,2 m, 6 m", ObjectShape.CYLINDER, 6.0, radius=0.1, color="#6B4F2A"
        ),
        ObjectTemplate(
            "portique_jeux",
            "Portique de jeux 3,5×2,5×2,4 m",
            ObjectShape.BOX,
            2.4,
            3.5,
            2.5,
            color="#C0392B",
            note="boîte englobante d'une structure ajourée",
        ),
        ObjectTemplate(
            "garage", "Garage 6×3×2,5 m", ObjectShape.BOX, 2.5, 6.0, 3.0, color="#9E9E9E"
        ),
        ObjectTemplate(
            "pergola",
            "Pergola 4×3×2,6 m",
            ObjectShape.BOX,
            2.6,
            4.0,
            3.0,
            color="#B08D57",
            note="boîte englobante d'une structure ajourée",
        ),
    )
}


def make_object(
    key: str, x: float, y: float, id: str | None = None, **overrides: Any
) -> SceneObject:
    """Instancie un objet du catalogue (`CATALOG`) en (x, y) Lambert-93."""
    try:
        tpl = CATALOG[key]
    except KeyError:
        raise KeyError(f"objet inconnu {key!r} ; disponibles : {sorted(CATALOG)}") from None
    return tpl.make(x, y, id, **overrides)
