"""Build the Skill wheel from the matching extension source in a disposable tree."""
import argparse
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]
ASSETS = ROOT / "skills/cloudpss-diagram-modeling/assets/sdk"


def replace(path, old, new):
    text = path.read_text(encoding="utf-8")
    if text.count(old) != 1:
        raise ValueError(f"Unexpected extension source at {path.name}: {old}")
    path.write_text(text.replace(old, new), encoding="utf-8")


def build(source):
    with tempfile.TemporaryDirectory() as folder:
        target = Path(folder)
        package = target / "src/auto_modeling"
        shutil.copytree(source / "src/auto_modeling", package, ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copy(source / "README.md", target)
        config = target / "pyproject.toml"
        shutil.copy(source / "pyproject.toml", config)
        replace(config, 'version = "0.1.0"', 'version = "0.1.0+runtime.1"')
        replace(config, "cloudpss==5.0.9", "cloudpss>=5.0.7,<=5.0.10,!=5.0.8,!=5.0.9")
        replace(config, "mirascript==0.1.103", "mirascript>=0.1.100,<=0.1.103,!=0.1.101,!=0.1.102")
        pins = package / "dynamic_pins.py"
        replace(pins, "def check_pin_definitions(definition, args):",
                "def check_pin_definitions(definition, args, instance_pins=None):")
        replace(pins, "definition.get('pins', [])}}, args)",
                "definition.get('pins', [])}}, args, component.get('pins'))")
        replace(pins, "        pins.append({'key':'ɵid-'+_string(row['ɵid']),", """        suffix = _string(row['ɵid'])
        candidates = ['ɵid-' + suffix, 'id-' + suffix]
        found = [key for key in candidates if key in (instance_pins or {})]
        if len(found) > 1:
            raise ValueError('Ambiguous dynamic pin keys for row ' + suffix)
        pins.append({'key': found[0] if found else candidates[0],""")
        replace(package / "component_checks.py", "check_pin_definitions(definition,local)",
                "check_pin_definitions(definition,local,raw_pins)")
        replace(package / "diagram_connections.py", "check_pin_definitions(definition,cell['args'])",
                "check_pin_definitions(definition,cell['args'],cell.get('pins'))")
        subprocess.run(["uv", "build", "--wheel", "--python", "3.12"], cwd=target, check=True)
        wheel = next((target / "dist").glob("*.whl"))
        manifest = ASSETS / "bundle.json"
        data = json.loads(manifest.read_bytes())
        old = ASSETS / data["wheel"]
        with zipfile.ZipFile(wheel) as archive:
            if archive.testzip() or "auto_modeling/project_migration_compiler.wasm" not in archive.namelist():
                raise ValueError("Incomplete SDK bundle")
        shutil.copy(wheel, ASSETS)
        data.update(wheel=wheel.name, sha256=hashlib.sha256(wheel.read_bytes()).hexdigest(),
                    version="0.1.0+runtime.1", python_tested="3.12",
                    runtime_pairs=[["5.0.7", "0.1.100"], ["5.0.10", "0.1.103"]])
        manifest.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        if old.name == "automodeling-0.1.0+sdk507.1-py3-none-any.whl":
            old.unlink()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    build(parser.parse_args().source.resolve())
