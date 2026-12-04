import runpy
import sys

folder = sys.argv[1]
extra = sys.argv[2:]
sys.argv = ["blender", "--", folder, *extra]
runpy.run_path(f"{folder}/import_blender.py", run_name="__main__")
