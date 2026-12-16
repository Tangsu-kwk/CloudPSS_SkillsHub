"""Install bundled SDK dependencies into a task-owned virtual environment."""
import argparse
import json
from pathlib import Path
import subprocess
import sys
import venv


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--venv', type=Path, required=True, help='Task-owned environment path')
    parser.add_argument('--plots', action='store_true', help='Include optional Plotly/Kaleido image rendering')
    parser.add_argument('--compatible-versions', action='store_true',
                        help='Let pip resolve the compatible SDK range instead of selecting the site baseline')
    args = parser.parse_args()
    target = args.venv.resolve()
    if target.exists() and not (target / 'pyvenv.cfg').is_file():
        raise ValueError('Target exists and is not a virtual environment; choose a new path')
    if not target.exists():
        venv.EnvBuilder(with_pip=True).create(target)
    python = target / ('Scripts/python.exe' if sys.platform == 'win32' else 'bin/python')
    from sdk_bootstrap import SKILL, verify_wheel
    bundled_wheel, _ = verify_wheel()
    wheel = str(bundled_wheel) + ('[job-plots]' if args.plots else '')
    command = [str(python), '-m', 'pip', 'install', wheel, '-r', str(SKILL / 'requirements.txt')]
    if not args.compatible_versions:
        command.extend(['cloudpss==5.0.7', 'mirascript==0.1.100'])
    result = subprocess.run(command, check=False)
    if result.returncode:
        return result.returncode
    print(json.dumps({'status': 'installed', 'python': str(python), 'plots': args.plots}))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
