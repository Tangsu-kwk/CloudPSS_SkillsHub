"""Offline layout audit for a built model diagram.

Checks that every component has a numeric position, that symbol bounding boxes
(from the library graphic definitions) do not overlap, and reports the canvas
extent so a delivery figure can be reviewed before submission. Reads only local
JSON: no credentials, no network.
"""
import argparse
import json
import math
from pathlib import Path
import sys
from xml.sax.saxutils import escape


def load_cells(document):
    """Return (components, edges) lists from a model document or toJSON dump."""
    doc = document.get('revision', document)
    implements = doc.get('implements') or {}
    diagram = implements.get('diagram') or {}
    cells = diagram.get('cells') or []
    if isinstance(cells, dict):
        cells = list(cells.values())
    components = [c for c in cells if isinstance(c, dict) and c.get('shape') == 'diagram-component']
    edges = [c for c in cells if isinstance(c, dict) and c.get('shape') == 'diagram-edge']
    return components, edges


def symbol_sizes(definitions):
    """definition rid -> (width, height) in px, from the library graphic block."""
    sizes = {}
    for rid, item in (definitions or {}).items():
        revision = item.get('revision', item) if isinstance(item, dict) else {}
        graphic = (revision or {}).get('graphic') or {}
        width, height = graphic.get('width'), graphic.get('height')
        if finite(width) and finite(height) and width > 0 and height > 0:
            sizes[rid] = (float(width), float(height))
    return sizes


def finite(value):
    return type(value) in (int, float) and math.isfinite(value)


def geometry(cell, key):
    value = cell.get(key)
    return value if isinstance(value, dict) else {}


def _box(cell, sizes, clearance=0.0):
    position = geometry(cell, 'position')
    x, y = position.get('x'), position.get('y')
    if not finite(x) or not finite(y):
        return None
    instance = geometry(cell, 'size')
    size = (instance.get('width'), instance.get('height'))
    if not all(finite(v) and v > 0 for v in size):
        definition = cell.get('definition')
        size = sizes.get(definition) if isinstance(definition, str) else None
    if size is None:
        return None
    width, height = size
    angle = cell.get('angle', 0)
    if not finite(angle):
        return None
    theta = math.radians(angle % 360)
    sine, cosine = abs(math.sin(theta)), abs(math.cos(theta))
    cx, cy = x + width / 2, y + height / 2
    dx, dy = (width * cosine + height * sine) / 2, (width * sine + height * cosine) / 2
    pad = float(clearance)
    return (cx - dx - pad, cy - dy - pad, cx + dx + pad, cy + dy + pad)


def _overlap(first, second):
    dx = min(first[2], second[2]) - max(first[0], second[0])
    dy = min(first[3], second[3]) - max(first[1], second[1])
    if dx > 1e-8 and dy > 1e-8:
        return dx * dy
    return 0.0


def audit(document, definitions=None, *, clearance=0.0, max_overlaps=200):
    components, edges = load_cells(document)
    sizes = symbol_sizes(definitions)
    boxes, missing, unknown = {}, [], {}
    canvases = {c['id']: c.get('canvas') for c in components}
    for cell in components:
        box = _box(cell, sizes, clearance)
        if box is None:
            position = geometry(cell, 'position')
            if not all(finite(v) for v in (position.get('x'), position.get('y'), cell.get('angle', 0))):
                missing.append({'id': cell.get('id'), 'label': cell.get('label')})
            else:
                rid = cell.get('definition')
                label = rid if isinstance(rid, str) else '<inline definition>'
                unknown[label] = unknown.get(label, 0) + 1
            continue
        boxes[cell['id']] = box

    overlaps = []
    ids = list(boxes)
    for i, first in enumerate(ids):
        for second in ids[i + 1:]:
            if canvases[first] != canvases[second]:
                continue
            area = _overlap(boxes[first], boxes[second])
            if area:
                overlaps.append({'a': first, 'b': second, 'area_px': area})
    labels = {c['id']: c.get('label') for c in components}
    for item in overlaps:
        item['label_a'] = labels.get(item['a'])
        item['label_b'] = labels.get(item['b'])
    overlaps.sort(key=lambda item: -item['area_px'])

    extent = {'x': max((b[2] for b in boxes.values()), default=0),
              'y': max((b[3] for b in boxes.values()), default=0)}
    status = 'issues' if missing or overlaps else ('partial' if unknown else 'clean')
    return {
        'status': status,
        'components': len(components),
        'checked_components': len(boxes),
        'edges': len(edges),
        'missing_positions': missing,
        'unknown_symbol_sizes': [{'definition': rid, 'count': n} for rid, n in sorted(unknown.items())],
        'overlap_count': len(overlaps),
        'overlaps': overlaps[:max_overlaps],
        'clearance_px': float(clearance),
        'canvas_extent': extent,
        'notes': [
            'Bounding boxes use the library graphic width/height from the supplied definitions.',
            'Straight or polyline edges crossing unrelated symbols are not detected offline; check the rendered canvas.',
        ],
    }


def require_layout(report, *, strict_overlap=True):
    if report['missing_positions']:
        raise ValueError('Layout audit found components without a position; see layout.json')
    if strict_overlap and report['overlap_count']:
        raise ValueError('Layout audit found overlapping symbol boxes; see layout.json')
    if strict_overlap and report['unknown_symbol_sizes']:
        raise ValueError('Layout audit is incomplete: missing symbol sizes')


def write_preview(document, definitions, out):
    """Render per-canvas boxes and routes. Endpoints are symbol centres."""
    components, edges = load_cells(document)
    sizes = symbol_sizes(definitions)
    paths = []
    for index, canvas in enumerate(dict.fromkeys(c.get('canvas') for c in components), 1):
        cells = {c['id']: c for c in components if c.get('canvas') == canvas}
        boxes = {key: box for key, c in cells.items() if (box := _box(c, sizes)) is not None}
        if not boxes:
            continue
        centers = {key: ((x1 + x2) / 2, (y1 + y2) / 2)
                   for key, (x1, y1, x2, y2) in boxes.items()}
        routes = []
        for edge in edges:
            ends = [(edge.get(end) or {}).get('cell') for end in ('source', 'target')]
            if not all(end in centers for end in ends):
                continue
            vertices = [(v['x'], v['y']) for v in edge.get('vertices', [])
                        if finite(v.get('x')) and finite(v.get('y'))]
            routes.append([centers[ends[0]], *vertices, centers[ends[1]]])
        extents = [*boxes.values(), *((x, y, x, y) for route in routes for x, y in route)]
        x1, y1 = min(b[0] for b in extents) - 24, min(b[1] for b in extents) - 24
        x2, y2 = max(b[2] for b in extents) + 24, max(b[3] for b in extents) + 24
        parts = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{x1} {y1} {x2-x1} {y2-y1}">']
        parts.append(f'<rect x="{x1}" y="{y1}" width="{x2-x1}" height="{y2-y1}" fill="white"/>')
        for route in routes:
            points = ' '.join(f'{x},{y}' for x, y in route)
            parts.append(f'<polyline points="{points}" fill="none" stroke="#527086" stroke-width="2"/>')
        for key, (left, top, right, bottom) in boxes.items():
            label = escape(str(cells[key].get('label') or key))
            parts.append(f'<rect x="{left}" y="{top}" width="{right-left}" height="{bottom-top}" '
                         'fill="#eef5fb" stroke="#26465e"/>')
            parts.append(f'<text x="{left+3}" y="{top+14}" font-size="12">{label}</text>')
        parts.append('</svg>')
        name = f'layout-preview-{index}.svg'
        (out / name).write_text('\n'.join(parts), encoding='utf8')
        paths.append({'canvas': canvas, 'file': name, 'drawn_components': len(boxes),
                      'total_components': len(cells), 'drawn_edges': len(routes)})
    return {'status': 'generated' if paths else 'unavailable',
            'endpoint_geometry': 'symbol_centres', 'canvases': paths}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--model', type=Path, required=True)
    parser.add_argument('--definitions', type=Path)
    parser.add_argument('--out', type=Path)
    parser.add_argument('--clearance', type=float, default=0.0)
    parser.add_argument('--allow-overlap', action='store_true', help='Report overlaps without failing')
    args = parser.parse_args(argv)
    model = json.loads(args.model.read_bytes())
    definitions = json.loads(args.definitions.read_bytes()) if args.definitions else None
    report = audit(model, definitions, clearance=args.clearance)
    if args.out:
        args.out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(json.dumps({k: report[k] for k in ('status', 'components', 'overlap_count',
                                             'canvas_extent')}))
    if report['missing_positions']:
        return 2
    try:
        require_layout(report, strict_overlap=not args.allow_overlap)
    except ValueError:
        return 2
    return 0


if __name__ == '__main__':
    sys.exit(main())
