#!/usr/bin/env bash
# Vérifie que terrain.glb s'ouvre dans F3D (libf3d, pip) ET dans Blender (module pip bpy),
# en CLI, hors écran, et produit des captures PNG.
# Usage : scripts/check_glb_viewers.sh [dossier_export=out/zone_test] [dossier_captures=docs/captures]
# Prérequis : uv, xvfb-run (F3D utilise GLX sous Xvfb : son EGL/OSMesa pip n'est pas disponible).
# Les outils sont installés HORS projet (venvs temporaires), jamais dans pyproject.toml.
set -euo pipefail
cd "$(dirname "$0")/.."
EXPORT="${1:-out/zone_test}"
CAPS="${2:-docs/captures}"
WORK="${VIEWERS_WORK:-/tmp/vueterrain_viewers}"
unset UV_NATIVE_TLS || true
mkdir -p "$WORK" "$CAPS"
[ -f "$EXPORT/terrain.glb" ] || { echo "absent : $EXPORT/terrain.glb (lancer l'export d'abord)"; exit 1; }

echo "== F3D (libf3d $(true))"
[ -d "$WORK/f3denv" ] || uv venv "$WORK/f3denv" >/dev/null
VIRTUAL_ENV="$WORK/f3denv" uv pip install -q f3d
xvfb-run -a -s "-screen 0 1280x1024x24" "$WORK/f3denv/bin/python" scripts/f3d_capture.py \
  "$EXPORT/terrain.glb" "$CAPS/f3d_terrain.png" 40

cp src/vueterrain/export/blender_script.py "$EXPORT/import_blender.py"  # script à jour
echo "== Blender (bpy, Python 3.11)"
[ -d "$WORK/bpyenv" ] || uv venv --python 3.11 "$WORK/bpyenv" >/dev/null
VIRTUAL_ENV="$WORK/bpyenv" uv pip install -q bpy
"$WORK/bpyenv/bin/python" scripts/bpy_run_import.py "$EXPORT" --render --samples 16 \
  --width 960 --pano-width 2048
cp "$EXPORT"/renders/render_*_persp.png "$CAPS/blender_perspective.png"
cp "$EXPORT"/renders/render_overview.png "$CAPS/blender_overview.png"
cp "$EXPORT"/renders/render_*_pano.png "$CAPS/blender_panorama.png"
uv run python scripts/shrink_captures.py "$CAPS"/f3d_terrain.png "$CAPS"/blender_perspective.png "$CAPS"/blender_panorama.png "$CAPS"/blender_overview.png
echo "OK : captures dans $CAPS"
