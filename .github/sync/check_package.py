"""Exercise setup staging without downloading a toolchain or using game data."""
import ast
import json
from pathlib import Path
import runpy
import sys

root = Path.cwd()
config = json.loads((root / 'game.json').read_text(encoding='utf-8'))
out = Path(sys.argv[1])
kit = runpy.run_path(str(root / 'third_party/recomp/tools/make-setup.py'))
project = kit['Project'](root)
kit['copy_kit'](out, project)
tools = out / 'setup/kit/tools'
extension = config.get('setup_extension')
if extension:
    source = root / 'tools' / (extension + '.py')
    if source.read_bytes() != (tools / source.name).read_bytes():
        sys.exit('Packaged setup extension differs from game source')
    for filename, method in [('setup.py', 'run'), ('setupgui.py', 'options')]:
        tree = ast.parse((tools / filename).read_text(encoding='utf-8'))
        keys = {n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)}
        calls = {n.func.attr for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)}
        if 'setup_extension' not in keys or method not in calls:
            sys.exit(f'{filename} lost its setup_extension {method} hook')
print(f'Validated staged setup for {project.id}')
