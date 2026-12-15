"""Optional explicit YAML configuration; environment values take priority."""
import os
from pathlib import Path
from urllib.parse import urlsplit


def configure_endpoint():
    """Use the host login origin when no explicit SDK endpoint is configured."""
    api = os.environ.get("CLOUDPSS_API_URL", "").strip()
    login = os.environ.get("CLOUDPSS_LOGIN_URL", "").strip()
    if not api and not login:
        if "CLOUDPSS_LOGIN_TOKEN" in os.environ or "CLOUDPSS_LOGIN_URL" in os.environ:
            raise ValueError("Missing CloudPSS API or login URL")
        return

    def origin(address):
        url = urlsplit(address)
        if (url.scheme not in ("http", "https") or not url.hostname or url.username is not None
                or url.query or url.fragment or (not api and url.path not in ("", "/"))):
            raise ValueError("Expected a CloudPSS service URL without credentials or login parameters")
        return url.scheme, url.hostname, url.port or (443 if url.scheme == "https" else 80)

    target = origin(api or login)
    if login and api and target != origin(login):
        raise ValueError("CloudPSS API and login origins differ")
    os.environ["CLOUDPSS_API_URL"] = (api or login).rstrip("/") + "/"


def configure_cloudpss(config_path=None):
    selected = config_path or os.environ.get('AUTOMODELING_CONFIG')
    values = _read_settings(selected) if selected is not None else {}
    for env, value in values.items():
        if not os.environ.get(env, '').strip():
            os.environ[env] = value
    configure_endpoint()
    if not os.environ.get('CLOUDPSS_TOKEN', '').strip():
        for alias in ('CLOUDPSS_LOGIN_TOKEN', 'SIMSTUDIO_TOKEN'):
            if token := os.environ.get(alias, '').strip():
                os.environ['CLOUDPSS_TOKEN'] = token
                break


def _read_settings(selected):
    path = Path(selected).expanduser().resolve()
    if not path.is_file():
        raise ValueError('Specified CloudPSS configuration file does not exist')
    import yaml
    try:
        data = yaml.safe_load(path.read_text(encoding='utf-8-sig')) or {}
        settings = data.get('cloudpss_settings', {})
        if not isinstance(settings, dict):
            raise ValueError
        values = {}
        for key, env in [('token', 'CLOUDPSS_TOKEN'), ('api_url', 'CLOUDPSS_API_URL')]:
            value = settings.get(key)
            if value is not None:
                if not isinstance(value, str):
                    raise ValueError
                values[env] = value
    except Exception:
        raise ValueError('Cannot read CloudPSS YAML settings; check file structure') from None
    return values
