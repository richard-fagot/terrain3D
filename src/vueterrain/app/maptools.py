"""Outils de placement sur la carte Leaflet : grille Lambert-93, coordonnées, aperçu d'objet.

Tout est calculé dans le navigateur, sans requête réseau ni bibliothèque supplémentaire :

* projection Lambert-93 (EPSG:2154, conique conforme sur GRS80) directe et inverse en
  JavaScript, vérifiée contre pyproj par les tests (écart < 1 mm) ;
* calque « Grille Lambert-93 » : pas choisi selon le zoom (0,5 m à 5 km) pour garder des
  lignes espacées d'au moins 18 pixels (0,5 m au zoom 22) ; une ligne sur cinq est renforcée ;
* encart des coordonnées Lambert-93 sous la souris et du pas de grille ;
* aperçu transparent de l'objet qui sera posé au clic (`GhostSpec`, contenu dynamique).

Le script de base est statique (carte non rechargée par Streamlit) ; l'aperçu est transmis par
le `FeatureGroup` dynamique via `window.vtGhost`. Les identifiants JavaScript n'ont pas de
« _ » : streamlit-folium réécrit les suffixes `_xxx` des variables folium.
"""

from __future__ import annotations

import json
from typing import Any

import folium
import numpy as np
from branca.element import MacroElement
from jinja2 import Template

from vueterrain.domain import SceneObject

GRID_LAYER_NAME = "Grille Lambert-93"
GRID_STEPS_M = (0.5, 1, 2, 5, 10, 20, 50, 100, 200, 500, 1000, 2000, 5000)
GRID_MIN_PX = 18

# Constantes Lambert-93 (IGN, NTG_71) : n, C, Xs, Ys ; GRS80 e ; méridien d'origine 3° E.
LAMBERT93_JS = """
var vtL93 = (function () {
  var E = 0.08181919104281579, N = 0.7256077650532670, C = 11754255.426096,
      XS = 700000.0, YS = 12655612.049876, L0 = 3.0 * Math.PI / 180.0;
  function fwd(lat, lon) {
    var p = lat * Math.PI / 180.0, s = Math.sin(p);
    var L = Math.log(Math.tan(Math.PI / 4 + p / 2) * Math.pow((1 - E * s) / (1 + E * s), E / 2));
    var R = C * Math.exp(-N * L), g = N * (lon * Math.PI / 180.0 - L0);
    return [XS + R * Math.sin(g), YS - R * Math.cos(g)];
  }
  function inv(x, y) {
    var dx = x - XS, dy = y - YS, R = Math.sqrt(dx * dx + dy * dy);
    var g = Math.atan2(dx, -dy), lon = L0 + g / N, L = -Math.log(R / C) / N;
    var p = 2 * Math.atan(Math.exp(L)) - Math.PI / 2;
    for (var i = 0; i < 10; i++) {
      var s = Math.sin(p);
      p = 2 * Math.atan(Math.pow((1 + E * s) / (1 - E * s), E / 2) * Math.exp(L)) - Math.PI / 2;
    }
    return [p * 180.0 / Math.PI, lon * 180.0 / Math.PI];
  }
  return {fwd: fwd, inv: inv};
})();
"""

_TOOLS_TEMPLATE = (
    """
{% macro script(this, kwargs) %}
"""
    + LAMBERT93_JS
    + """
(function (map, grid) {
  var STEPS = {{ this.steps }}, MINPX = {{ this.min_px }};
  var info = L.control({position: 'bottomleft'});
  info.onAdd = function () {
    var d = L.DomUtil.create('div', 'vt-info');
    d.style.cssText = 'background:rgba(255,255,255,.85);padding:2px 6px;border-radius:4px;'
      + 'font:12px/1.4 sans-serif;color:#111;min-width:16em';
    d.innerHTML = 'Lambert-93 : survolez la carte';
    return d;
  };
  info.addTo(map);
  var gridStep = null, lastXY = null;
  function fmt(v) { return v.toFixed(1).replace('.', ','); }
  function showInfo() {
    var t = lastXY ? ('x ' + fmt(lastXY[0]) + ' · y ' + fmt(lastXY[1]) + ' (L93)')
                   : 'Lambert-93 : survolez la carte';
    if (gridStep !== null) { t += ' · grille ' + String(gridStep).replace('.', ',') + ' m'; }
    info.getContainer().innerHTML = t;
  }
  function metersPerPixel() {
    var c = map.getSize().divideBy(2);
    var a = map.containerPointToLatLng(c), b = map.containerPointToLatLng(c.add([100, 0]));
    var pa = vtL93.fwd(a.lat, a.lng), pb = vtL93.fwd(b.lat, b.lng);
    return Math.hypot(pb[0] - pa[0], pb[1] - pa[1]) / 100.0;
  }
  function line(x0, y0, x1, y1, major) {
    var pts = [];
    for (var k = 0; k <= 4; k++) {
      var ll = vtL93.inv(x0 + (x1 - x0) * k / 4, y0 + (y1 - y0) * k / 4);
      pts.push(ll);
    }
    return L.polyline(pts, {color: '#ff00ff', weight: major ? 1.6 : 0.8,
      opacity: major ? 0.95 : 0.6, interactive: false});
  }
  function drawGrid() {
    grid.clearLayers();
    if (!map.hasLayer(grid)) { gridStep = null; showInfo(); return; }
    var mpp = metersPerPixel(), step = null;
    for (var i = 0; i < STEPS.length; i++) {
      if (STEPS[i] / mpp >= MINPX) { step = STEPS[i]; break; }
    }
    gridStep = step;
    if (step === null) { showInfo(); return; }
    var b = map.getBounds(), xs = [], ys = [];
    [b.getNorthWest(), b.getNorthEast(), b.getSouthWest(), b.getSouthEast()].forEach(
      function (p) { var q = vtL93.fwd(p.lat, p.lng); xs.push(q[0]); ys.push(q[1]); });
    var x0 = Math.floor(Math.min.apply(null, xs) / step) * step,
        x1 = Math.ceil(Math.max.apply(null, xs) / step) * step,
        y0 = Math.floor(Math.min.apply(null, ys) / step) * step,
        y1 = Math.ceil(Math.max.apply(null, ys) / step) * step;
    if ((x1 - x0) / step + (y1 - y0) / step > 600) { showInfo(); return; }
    var maj = step * 5;
    for (var x = x0; x <= x1 + 1e-6; x += step) {
      grid.addLayer(line(x, y0, x, y1, Math.abs(x / maj - Math.round(x / maj)) < 1e-6));
    }
    for (var y = y0; y <= y1 + 1e-6; y += step) {
      grid.addLayer(line(x0, y, x1, y, Math.abs(y / maj - Math.round(y / maj)) < 1e-6));
    }
    showInfo();
  }
  map.on('moveend zoomend', drawGrid);
  map.on('overlayadd overlayremove', function () { setTimeout(drawGrid, 0); });
  setTimeout(drawGrid, 0);

  var ghost = null;
  function hideGhost() { if (ghost && map.hasLayer(ghost)) { map.removeLayer(ghost); } }
  function drawGhost() {
    var spec = window.vtGhost;
    if (!spec || !lastXY) { hideGhost(); return; }
    var pts = spec.pts.map(function (d) { return vtL93.inv(lastXY[0] + d[0], lastXY[1] + d[1]); });
    if (!ghost) {
      ghost = L.polygon(pts, {color: spec.color, weight: 2, dashArray: '4 3', fill: true,
        fillColor: spec.color, fillOpacity: 0.35, interactive: false});
    } else {
      ghost.setLatLngs(pts);
      ghost.setStyle({color: spec.color, fillColor: spec.color});
    }
    if (!map.hasLayer(ghost)) { ghost.addTo(map); }
  }
  window.vtGhostRefresh = drawGhost;
  map.on('mousemove', function (e) {
    lastXY = vtL93.fwd(e.latlng.lat, e.latlng.lng);
    showInfo();
    drawGhost();
  });
  map.on('mouseout', function () { lastXY = null; showInfo(); hideGhost(); });
})({{ this._parent.get_name() }}, {{ this.grid.get_name() }});
{% endmacro %}
"""
)


class PlacementTools(MacroElement):
    """Grille Lambert-93, encart de coordonnées et support de l'aperçu d'objet (statique)."""

    _template = Template(_TOOLS_TEMPLATE)

    def __init__(self, grid: folium.FeatureGroup) -> None:
        super().__init__()
        self._name = "PlacementTools"
        self.grid = grid
        self.steps = json.dumps(list(GRID_STEPS_M))
        self.min_px = GRID_MIN_PX


class GhostSpec(MacroElement):
    """Aperçu de l'objet à poser (`None` = aucun) ; à ajouter au `FeatureGroup` dynamique."""

    _template = Template(
        """
{% macro script(this, kwargs) %}
window.vtGhost = {{ this.spec }};
if (window.vtGhostRefresh) { window.vtGhostRefresh(); }
{% endmacro %}
"""
    )

    def __init__(self, obj: SceneObject | None) -> None:
        super().__init__()
        self._name = "GhostSpec"
        self.spec = json.dumps(ghost_spec(obj))


def ghost_spec(obj: SceneObject | None) -> dict[str, Any] | None:
    """Emprise relative au point cliqué (décalages Lambert-93 en m) et couleur de l'aperçu."""
    if obj is None:
        return None
    fp = obj.footprint_xy(n_cyl=32) - np.array([obj.x, obj.y])
    pts = [[round(float(dx), 3), round(float(dy), 3)] for dx, dy in fp]
    return {"pts": pts, "color": obj.color}


def add_placement_tools(m: folium.Map) -> folium.FeatureGroup:
    """Ajoute le calque de grille (masqué au départ) et les outils ; renvoie le calque."""
    grid = folium.FeatureGroup(name=GRID_LAYER_NAME, overlay=True, show=False)
    grid.add_to(m)
    PlacementTools(grid).add_to(m)
    return grid
