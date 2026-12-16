"""Optional explicit YAML configuration; environment values take priority."""
import os
from pathlib import Path
from urllib.parse import urlsplit


def configure_endpoint():
    """A SimBot login is one indivisible binding, including on site switches."""
    hosted = "CLOUDPSS_LOGIN_URL" in os.environ or "CLOUDPSS_LOGIN_TOKEN" in os.environ
    address = os.getenv("CLOUDPSS_LOGIN_URL" if hosted else "CLOUDPSS_API_URL", "").strip()
    if hosted:
        token = os.getenv("CLOUDPSS_LOGIN_TOKEN", "").strip()
        if not address or not token:
            raise ValueError("Incomplete SimBot login: both login URL and token are required")
    elif not address:
        return False

    url = urlsplit(address)
    if (url.scheme not in ("http", "https") or not url.hostname or url.username is not None
            or url.query or url.fragment or (hosted and url.path not in ("", "/"))
            or any(c.isspace() or c == chr(92) for c in address)):
        raise ValueError("Expected a CloudPSS service root without credentials or login parameters")
    if url.port == 0:
        raise ValueError("Invalid CloudPSS service port")
    os.environ["CLOUDPSS_API_URL"] = address.rstrip("/") + "/"
    if hosted:
        os.environ["CLOUDPSS_TOKEN"] = token
    return hosted


def configure_cloudpss(config_path=None):
    if "CLOUDPSS_LOGIN_URL" in os.environ or "CLOUDPSS_LOGIN_TOKEN" in os.environ:
        configure_endpoint()
        return
    selected = config_path or os.environ.get('AUTOMODELING_CONFIG')
    values = _read_settings(selected) if selected is not None else {}
    for env, value in values.items():
        if not os.environ.get(env, '').strip():
            os.environ[env] = value
    configure_endpoint()
    if not os.environ.get('CLOUDPSS_TOKEN', '').strip():
        if token := os.getenv('SIMSTUDIO_TOKEN', '').strip():
            os.environ['CLOUDPSS_TOKEN'] = token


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


def current_endpoint():
    return os.getenv("CLOUDPSS_API_URL", "").strip().rstrip("/") or "https://cloudpss.net"
