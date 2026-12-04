import sys

import f3d

glb, out = sys.argv[1], sys.argv[2]
elev = float(sys.argv[3]) if len(sys.argv) > 3 else 45.0
eng = f3d.Engine.create(True)  # offscreen
eng.window.size = (1280, 720)
eng.options["render.light.intensity"] = 2.5
eng.options["render.background.color"] = [0.75, 0.82, 0.92]
eng.scene.add(glb)
cam = eng.window.camera
cam.reset_to_bounds()
cam.elevation(elev - 0)  # remonte la caméra au-dessus du terrain
cam.reset_to_bounds()
img = eng.window.render_to_image()
img.save(out)
print("saved", out, img.width, img.height)
