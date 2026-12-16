"""Compare serialized CloudPSS models without retaining their contents."""
import hashlib
import json


def fingerprint(document):
    canonical = json.dumps(document, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(canonical.encode()).hexdigest()


def changed_paths(before, after, path=()):
    if type(before) is not type(after):
        yield path
    elif isinstance(before, dict):
        for key in sorted(before.keys() | after.keys()):
            if key not in before or key not in after:
                yield path + (key,)
            else:
                yield from changed_paths(before[key], after[key], path + (key,))
    elif isinstance(before, list):
        if len(before) != len(after):
            yield path
        else:
            for index, pair in enumerate(zip(before, after)):
                yield from changed_paths(pair[0], pair[1], path + (index,))
    elif before != after:
        yield path


def readback_report(expected, actual):
    metadata = {("createdAt",), ("updatedAt",), ("revision", "createdAt")}
    changes = list(changed_paths(expected, actual))
    return {
        "readback_verified": all(path in metadata for path in changes),
        "changed_paths": [path for path in changes if path not in metadata],
        "metadata_changes": [path for path in changes if path in metadata],
    }


def check_allowed(before, after, allowed):
    paths = list(changed_paths(before, after))
    for path in paths:
        if not any(prefix and path[:len(prefix)] == tuple(prefix) for prefix in allowed):
            raise ValueError(f"Unexpected change outside authorized fields: {path}")
    return paths


def require_baseline(rid, expected, actual):
    if actual.get("rid") != rid or expected != fingerprint(actual):
        raise ValueError("Remote baseline changed or RID mismatch; reconcile before writing")
