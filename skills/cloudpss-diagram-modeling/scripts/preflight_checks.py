"""Supplement SDK checks for the selected CloudPSS power-flow function."""
import argparse
from collections import defaultdict
from copy import deepcopy
import json
import math
from pathlib import Path

from layout_audit import load_cells

POWER_FLOW_FUNCTIONS = {"function/CloudPSS/power-flow", "function/CloudPSS/three-phase-powerFlow"}
LINE_BANDS = {"R1": (0.004, 0.3), "Xl1": (0.10, 1.0), "Xc1": (0.005, 5.0)}


def _number(value):
    return type(value) in (int, float) and math.isfinite(value)


def check(document, *, definitions=None, config_index=None, job_index=None, evaluated=None):
    jobs = document.get("jobs") or []
    if job_index is None and len(jobs) == 1:
        job_index = 0
    rid = jobs[job_index].get("rid") if job_index is not None else None
    report = {"status": "not_applicable" if rid else "not_selected", "function_rid": rid,
              "config_index": config_index, "job_index": job_index, "problems": []}
    if rid not in POWER_FLOW_FUNCTIONS:
        return report

    if config_index is None:
        config_index = document.get("context", {}).get("currentConfig", 0)
    report["config_index"] = config_index
    if definitions is None:
        report["status"] = "partial"
        report["reason"] = "Public definitions are required to evaluate active parameters"
        return report
    if evaluated is None:
        from auto_modeling.component_checks import prepare_component_checks
        selected = deepcopy(document)
        selected.setdefault("context", {})["currentConfig"] = config_index
        checked = prepare_component_checks(selected, definitions=definitions)
        if any(p["level"] == "error" for p in checked["problems"]):
            report.update(status="issues", problems=checked["problems"])
            return report
        evaluated = checked["document"]

    components, edges = load_cells(evaluated)
    by_id = {cell["id"]: cell for cell in components}
    neighbours = defaultdict(set)
    for edge in edges:
        source, target = [(edge.get(end) or {}).get("cell") for end in ("source", "target")]
        if source in by_id and target in by_id:
            neighbours[source].add(target)
            neighbours[target].add(source)

    def issue(cell, code, detail, level="warning"):
        report["problems"].append({"level": level, "code": code, "component": cell["id"],
                                   "label": cell.get("label"), "detail": detail})

    buses = defaultdict(list)
    for cell in components:
        if (cell.get("props") or {}).get("enabled") is False:
            continue
        identity = cell.get("definition")
        definition = identity if isinstance(identity, dict) else definitions.get(identity, {})
        revision = definition.get("revision", definition)
        fields = {f["key"]: f for g in revision.get("parameters", []) for f in g.get("items", [])}
        args = cell.get("args") or {}
        bus_type = fields.get("BusType", {})
        choices = {str(item["key"]): (item.get("description") or item.get("name"))
                   for item in bus_type.get("choices", [])}
        mode = choices.get(str(args.get("BusType")))
        if mode in {"PQ Bus", "PV Bus", "Slack Bus"}:
            direct_buses = [key for key in neighbours[cell["id"]]
                            if str(by_id[key].get("definition", "")).endswith("_newBus_3p")
                            and (by_id[key].get("props") or {}).get("enabled") is not False]
            if not direct_buses:
                issue(cell, "bus_binding_review",
                      "No direct supported bus neighbour found. Verify effective terminals and named nodes.")
            for key in direct_buses:
                buses[key].append(cell)
            bounds = ("pf_Vmin", "pf_Vmax") if mode == "PQ Bus" else ("pf_Qmin", "pf_Qmax")
            low, high = [args.get(key) for key in bounds]
            if set(bounds) <= fields.keys() and _number(low) and _number(high) and low >= high:
                issue(cell, "invalid_active_limits", f"{mode}: {bounds[0]}={low}, {bounds[1]}={high}", "error")

        if fields.get("Length", {}).get("unit") == "km":
            units = {"R1": "Ω/km", "Xl1": "Ω/km", "Xc1": "MΩ*km"}
            for key, (lower, upper) in LINE_BANDS.items():
                value = args.get(key)
                if fields.get(key, {}).get("unit") == units[key] and _number(value) and value and not lower <= value <= upper:
                    issue(cell, "line_magnitude_review",
                          f"{key}={value}; verify against source quantity and definition unit")

    for attached in buses.values():
        if len(attached) > 1:
            issue(attached[0], "shared_bus_nodes", f"Verify solver support for nodes {[c['id'] for c in attached]}")
    report["status"] = "issues" if any(p["level"] == "error" for p in report["problems"]) else "clean"
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", type=Path, required=True)
    parser.add_argument("--definitions", type=Path)
    parser.add_argument("--config-index", type=int)
    parser.add_argument("--job-index", type=int)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    from sdk_bootstrap import activate
    activate()
    report = check(json.loads(args.model.read_bytes()),
                   definitions=json.loads(args.definitions.read_bytes()) if args.definitions else None,
                   config_index=args.config_index, job_index=args.job_index)
    text = json.dumps(report, ensure_ascii=False, indent=2)
    if args.out:
        args.out.write_text(text + "\n", encoding="utf8")
    print(text)
    return 2 if report["status"] == "issues" else 0


if __name__ == "__main__":
    raise SystemExit(main())
