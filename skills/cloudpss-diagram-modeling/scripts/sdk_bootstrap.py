"""Load the bundled wheel without depending on the original development tree."""
import hashlib
import importlib.metadata
import importlib.util
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import zipfile

SKILL = Path(__file__).resolve().parents[1]


def verify_wheel():
    manifest = json.loads((SKILL / 'assets/sdk/bundle.json').read_text(encoding='utf-8'))
    wheel = SKILL / 'assets/sdk' / manifest['wheel']
    digest = hashlib.sha256(wheel.read_bytes()).hexdigest()
    if digest != manifest['sha256']:
        raise RuntimeError('Bundled SDK checksum mismatch; restore the verified wheel')
    return wheel, digest


def activate():
    # Complete host bindings must precede the first SDK import. Local-only
    # commands can still run when the host has not completed login.
    if "CLOUDPSS_LOGIN_URL" in os.environ or "CLOUDPSS_LOGIN_TOKEN" in os.environ:
        from configure_cloudpss import configure_endpoint
        try:
            configure_endpoint()
        except ValueError:
            # Online entry points validate again before contacting the service.
            os.environ.pop("CLOUDPSS_TOKEN", None)
            os.environ.pop("CLOUDPSS_API_URL", None)
    wheel, digest = verify_wheel()
    cache = Path(tempfile.gettempdir()) / 'cloudpss-shitu-sdk' / digest
    ready = cache / '.ready'
    if not ready.is_file():
        cache.parent.mkdir(parents=True, exist_ok=True)
        staging = Path(tempfile.mkdtemp(prefix='extract-', dir=cache.parent))
        try:
            with zipfile.ZipFile(wheel) as archive:
                for name in archive.namelist():
                    if not (staging / name).resolve().is_relative_to(staging.resolve()):
                        raise ValueError('Invalid wheel member path')
                archive.extractall(staging)
            (staging / '.ready').write_text(digest, encoding='ascii')
            try:
                staging.rename(cache)
            except OSError:
                if not ready.is_file():
                    raise
        finally:
            if staging.exists():
                shutil.rmtree(staging)
    loaded = sys.modules.get('auto_modeling')
    if loaded and not Path(loaded.__file__).resolve().is_relative_to(cache.resolve()):
        raise RuntimeError('A different auto_modeling is already loaded; use a fresh Python process')
    sys.path.insert(0, str(cache))
    if importlib.util.find_spec('cloudpss') is not None and importlib.util.find_spec('mirascript') is not None:
        from cloudpss_compat import apply_compat
        apply_compat()
    return cache


def doctor(*, check_auth=False, config=None, verbose=False, check_capabilities=False):
    cache = activate()
    from configure_cloudpss import configure_cloudpss
    # Explicit auth check loads only the requested configuration, without printing it.
    config_error = None
    if check_auth:
        try:
            configure_cloudpss(config)
        except ValueError as exc:
            config_error = str(exc)
    versions = {}
    for name in ('cloudpss', 'mirascript', 'requests', 'py-ubjson', 'websocket-client', 'PyYAML'):
        try:
            versions[name] = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            versions[name] = None
    issues = [name + ' is missing' for name, value in versions.items() if value is None]
    differences = []
    for name, expected in [('cloudpss', '5.0.7'), ('mirascript', '0.1.100'), ('websocket-client', '1.9.2')]:
        if versions[name] is not None and versions[name] != expected:
            differences.append(name + ' version differs from validated ' + expected)
    if sys.version_info < (3, 12):
        issues.append('Python >=3.12 is required')
    auth = bool(os.environ.get('CLOUDPSS_TOKEN', '').strip()) if check_auth else None
    if config_error:
        issues.append(config_error)
    if check_auth and not auth:
        issues.append('CLOUDPSS_TOKEN is missing; inject credentials or provide --config')
    details = {"version_notes": differences} if verbose else {}
    if check_capabilities and not issues:
        try:
            from cloudpss.model.implements.component import Component
            from cloudpss.model.check.scope import Scope
            from auto_modeling.diagram_aux import model_from_document
            Component({})
            if not callable(model_from_document) or not hasattr(Scope, "__getitem__"):
                raise TypeError("Missing diagram capabilities")
            details["diagram_import"] = True
        except Exception as error:
            issues.append("Diagram capability: " + type(error).__name__)
    return {**details, 'status': 'issues' if issues else 'ok', 'python': sys.executable,
            'skill': str(SKILL), 'sdk_runtime': str(cache), 'dependencies': versions,
            'api_url_configured': bool(os.getenv('CLOUDPSS_API_URL', '').strip()) if check_auth else None,
            'token_configured': auth, 'authentication_verified_online': False,
            'node_available': bool(os.environ.get('AUTOMODELING_NODE') or shutil.which('node')),
            'plot_render_packages': {name: importlib.util.find_spec(name) is not None for name in ('plotly', 'kaleido')},
            'issues': issues, 'network_used': False}
