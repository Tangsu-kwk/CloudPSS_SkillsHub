from __future__ import annotations

import csv
import copy
import hashlib
import json
import math
import os
import re
import time
from contextlib import contextmanager
from tempfile import TemporaryDirectory
from uuid import uuid4
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from cloudpss import Model, setToken

from .component_metadata import resolve_current_parameter_metadata
from .connection_resolution import current_topology, resolve as resolve_connections, number as voltage_number


DEFAULT_MODEL_RID = "model/CloudPSS/IEEE3"
DEFAULT_MODEL_FETCH_TIMEOUT = 120.0
DEFAULT_RESULTS_DIR = Path("results") / "short_circuit_analysis_result"
EMT_FUNCTIONS = {"function/CloudPSS/emtp", "function/CloudPSS/emtps"}


def _default_output_dir() -> Path:
    return Path.cwd() / DEFAULT_RESULTS_DIR


def _safe_path_part(value: str, fallback: str) -> str:
    text = re.sub(r"[^A-Za-z0-9._-]+", "_", str(value or "")).strip("._")
    return text or fallback


def _task_id_from_job(job: Any) -> str:
    task_id = str(getattr(job, "id", "") or "").strip()
    if not task_id:
        raise RuntimeError("CloudPSS EMT job did not return an id")
    return task_id


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def _safe_channel_filename(channel_name: str) -> str:
    """Return a cross-platform filename while preserving the channel in the CSV header."""
    filename = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", str(channel_name)).strip()
    filename = filename.rstrip(". ") or "channel"
    reserved = {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{index}" for index in range(1, 10)),
        *(f"LPT{index}" for index in range(1, 10)),
    }
    if filename.upper().split(".", 1)[0] in reserved:
        filename = f"channel_{filename}"
    return f"{filename}.csv"


def _emit_stage(stage: str) -> None:
    print(f"SCA_STAGE={stage}", flush=True)


def _configure_cloudpss_auth() -> None:
    """Map host-provided credentials to the variable consumed by cloudpss SDK."""
    token = next(
        (
            value.strip()
            for name in (
                "CLOUDPSS_TOKEN",
                "CLOUDPSS_LOGIN_TOKEN",
                "SIMSTUDIO_TOKEN",
            )
            if (value := os.environ.get(name)) and value.strip()
        ),
        None,
    )
    if token is None:
        raise RuntimeError("CloudPSS authentication is not configured by the host")
    setToken(token)


def load_model_from_source(
    source: str,
    *,
    fetch_timeout: float = DEFAULT_MODEL_FETCH_TIMEOUT,
):
    candidate = Path(source).expanduser()
    if candidate.exists():
        return Model.load(str(candidate))
    # The SDK otherwise waits indefinitely on a stalled GraphQL request.
    return Model.fetch(source, timeout=(10.0, float(fetch_timeout)))


def load_prepared_workspace(handoff: str | Path):
    """Load the exact exported document and recheck the selected EMT binding."""
    record = json.loads(Path(handoff).read_bytes())
    model_path = Path(record["model_document"])
    raw = model_path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != record["sha256"]:
        raise ValueError("Workspace document no longer matches the export digest")
    doc = json.loads(raw)
    if doc.get("rid") != record["source_rid"] or doc["revision"].get("hash") != record["baseline_revision"]:
        raise ValueError("Workspace source identity no longer matches")
    binding = record["binding"]
    ji, ci = binding["job_index"], binding["config_index"]
    if type(ji) is not int or not 0 <= ji < len(doc["jobs"]):
        raise ValueError("Invalid EMT scheme index")
    if type(ci) is not int or not 0 <= ci < len(doc["configs"]):
        raise ValueError("Invalid parameter scheme index")
    job = doc["jobs"][ji]
    if (job["rid"] not in {"function/CloudPSS/emtp", "function/CloudPSS/emtps"}
            or (job["rid"], job["name"], doc["configs"][ci]["name"])
            != (binding["job_rid"], binding["job_name"], binding["config_name"])):
        raise ValueError("Workspace EMT or parameter scheme identity differs")
    cells = doc["revision"]["implements"]["diagram"]["cells"]
    source, recorder = cells[binding["component"]], cells[binding["recorder"]]
    recorder_name = _source_text(recorder["args"].get("Name"))
    registrations = [row for row in job["args"]["output_channels"] if binding["recorder"] in row["4"]]
    if (source["args"].get(binding["signal_arg"]) != binding["signal"]
            or recorder["definition"] != "model/CloudPSS/_newChannel"
            or recorder["canvas"] != source["canvas"]
            or recorder["pins"].get("0") != binding["signal"]
            or recorder_name != binding["signal"]
            or _number(recorder["args"].get("Dim")) != binding["dimension"]
            or registrations != [binding["output_row"]]):
        raise ValueError("Workspace current signal, recorder or EMT output registration differs")
    record["model_document"] = str(model_path)
    return Model(doc), record


def _json_safe(value: Any) -> Any:
    """Convert SDK objects into JSON-safe values without exposing credentials."""
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    to_json = getattr(value, "toJSON", None)
    if callable(to_json):
        return _json_safe(to_json())
    return str(value)


def _number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value.strip())
        except ValueError:
            return None
    return None


def _find_voltage_candidates(value: Any, path: str = "") -> list[dict[str, Any]]:
    candidates: list[dict[str, Any]] = []
    if isinstance(value, dict):
        lowered = {str(key).lower().replace("_", ""): key for key in value}
        unit = str(value.get("unit", value.get("units", ""))).lower()
        for normalized in (
            "basevoltagekv",
            "nominalvoltagekv",
            "ratedvoltagekv",
            "voltagebasekv",
        ):
            if normalized in lowered:
                number = _number(value[lowered[normalized]])
                if number is not None and number > 0:
                    candidates.append({"path": f"{path}.{lowered[normalized]}", "value_kv": number})
        if unit in {"kv", "kilovolt", "kilovolts"}:
            for key in ("value", "default", "val"):
                number = _number(value.get(key))
                if number is not None and number > 0:
                    candidates.append({"path": f"{path}.{key}", "value_kv": number})
        for key, item in value.items():
            child_path = f"{path}.{key}" if path else str(key)
            candidates.extend(_find_voltage_candidates(item, child_path))
    elif isinstance(value, list):
        for index, item in enumerate(value):
            candidates.extend(_find_voltage_candidates(item, f"{path}[{index}]"))
    return candidates


def _source_number(value: Any) -> float | None:
    if isinstance(value, dict) and "source" in value:
        return _number(value["source"])
    return _number(value)


def _source_text(value: Any) -> str | None:
    if isinstance(value, dict) and "source" in value:
        value = value["source"]
    if value is None:
        return None
    text = str(value).strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in {"'", '"'}:
        text = text[1:-1]
    return text or None


def _diagram_variables(model_json: dict[str, Any]) -> dict[str, Any]:
    revision = model_json.get("revision", {})
    implements = revision.get("implements", {}) if isinstance(revision, dict) else {}
    diagram = implements.get("diagram", {}) if isinstance(implements, dict) else {}
    variables = diagram.get("variables", []) if isinstance(diagram, dict) else []
    return {
        item.get("key"): item.get("value")
        for item in variables
        if isinstance(item, dict) and item.get("key")
    }


THREE_PHASE_FAULT_RESISTOR = "model/CloudPSS/_newFaultResistor_3p"
PHASE_CHOICES = {"0": "", "1": "A", "2": "B", "3": "AB", "4": "C", "5": "AC", "6": "BC", "7": "ABC"}
FAULT_TYPES = {1: "single_phase_fault", 2: "two_phase_fault", 3: "three_phase_fault"}
CURRENT_ONLY_FAULTS = {"single_phase_fault", "two_phase_fault", "single_branch_event"}


def _fault_context(component_json: dict[str, Any]) -> dict[str, Any]:
    faults: list[dict[str, Any]] = []
    for component_id, component in component_json.items():
        if not isinstance(component, dict):
            continue
        definition = str(component.get("definition") or "")
        if "faultresistor" not in definition.lower():
            continue
        args = component.get("args") if isinstance(component.get("args"), dict) else {}
        props = component.get("props") if isinstance(component.get("props"), dict) else {}
        enabled = props.get("enabled")
        if enabled is False:
            continue
        code = (_source_text(args["ft"]) if "ft" in args else "0") if definition == THREE_PHASE_FAULT_RESISTOR else None
        phases = PHASE_CHOICES.get(code)
        if phases == "":
            continue
        fault_type = (FAULT_TYPES[len(phases)] if phases else
                      "single_branch_event" if definition == "model/CloudPSS/_newFaultResistor" else
                      "unresolved_fault_type")
        name = args.get("Name") or component.get("label") or component_id
        current_channel = _source_text(args.get("I"))
        voltage_channel = _source_text(args.get("V"))
        faults.append(
            {
                "id": component_id,
                "name": name,
                "definition": definition,
                "current_channel": current_channel,
                "voltage_channel": voltage_channel,
                "start_time_s": _source_number(args.get("fs")),
                # CloudPSS uses `fe` for fault end time; `ft` is the fault type code.
                "end_time_s": _source_number(args.get("fe")),
                "fault_type": fault_type,
                "fault_type_code": code,
                "fault_phases": list(phases or ""),
                "component_enabled_verified": enabled is None or enabled is True,
            }
        )
    return {"count": len(faults), "active": faults}


def _resolve_target_fault(
    faults: dict[str, Any], target_fault_id: str | None = None
) -> dict[str, Any] | None:
    """Select one analysis target while retaining all faults in the EMT model."""
    active = [fault for fault in faults.get("active", []) if isinstance(fault, dict)]
    if not active:
        return None
    if len(active) == 1 and not target_fault_id:
        return active[0]
    if target_fault_id:
        wanted = str(target_fault_id).strip()
        matches = [
            fault
            for fault in active
            if str(fault.get("id") or "") == wanted
            or str(fault.get("name") or "") == wanted
        ]
        if len(matches) == 1:
            return matches[0]
        if not matches:
            raise ValueError(
                f"No active fault matches analysis.target_fault_id {wanted!r}."
            )
        raise ValueError(
            f"analysis.target_fault_id {wanted!r} matches more than one active fault."
        )
    if len(active) > 1:
        choices = ", ".join(
            f"{fault.get('id')} ({fault.get('name')})" for fault in active
        )
        raise ValueError(
            "Multiple active faults were found. Specify analysis.target_fault_id "
            "using one fault component ID or name; other active faults remain in the EMT "
            f"scenario. Available faults: {choices}."
        )
    return active[0]


def inspect_fault_candidates_from_source(
    source: str,
    *,
    fetch_timeout: float = DEFAULT_MODEL_FETCH_TIMEOUT,
) -> dict[str, Any]:
    """List active fault targets without starting EMT or resolving waveform metadata."""
    if not isinstance(source, str) or not source.strip():
        raise ValueError("A CloudPSS model RID or local model path is required")
    _configure_cloudpss_auth()
    model = load_model_from_source(source, fetch_timeout=fetch_timeout)
    components = model.getAllComponents()
    component_json = {
        str(component_id): _json_safe(component.toJSON())
        for component_id, component in components.items()
    }
    active_faults = [
        {
            "id": fault.get("id"),
            "name": fault.get("name"),
            "definition": fault.get("definition"),
            "start_time_s": fault.get("start_time_s"),
            "end_time_s": fault.get("end_time_s"),
            "fault_type": fault.get("fault_type"),
            "fault_type_code": fault.get("fault_type_code"),
            "fault_phases": fault.get("fault_phases", []),
            "component_enabled_verified": fault.get("component_enabled_verified"),
        }
        for fault in _fault_context(component_json).get("active", [])
        if isinstance(fault, dict)
    ]
    selected = active_faults[0] if len(active_faults) == 1 else None
    if selected and (selected["fault_type"] in {"single_branch_event", "unresolved_fault_type"}
                     or not selected["component_enabled_verified"]):
        selected = None
    return {
        "model": {
            "name": getattr(model, "name", ""),
            "rid": getattr(model, "rid", "") or source,
        },
        "fault_count": len(active_faults),
        "faults": active_faults,
        "selection_required": bool(active_faults) and selected is None,
        "target_fault_id": selected.get("id") if selected else None,
        "emt_schemes": [{"index": i, "name": job.get("name"), "rid": job["rid"]}
                        for i, job in enumerate(getattr(model, "jobs", [])) if job["rid"] in EMT_FUNCTIONS],
        "parameter_schemes": [{"index": i, "name": config.get("name")}
                              for i, config in enumerate(getattr(model, "configs", []))],
        "current_job_index": getattr(model, "context", {}).get("currentJob"),
        "current_config_index": getattr(model, "context", {}).get("currentConfig"),
        "emt_started": False,
    }


def _diagram_cells(model_json: dict[str, Any]) -> dict[str, Any]:
    revision = model_json.get("revision", {})
    implements = revision.get("implements", {}) if isinstance(revision, dict) else {}
    diagram = implements.get("diagram", {}) if isinstance(implements, dict) else {}
    cells = diagram.get("cells", {}) if isinstance(diagram, dict) else {}
    if isinstance(cells, dict):
        return cells
    if isinstance(cells, list):
        return {
            str(cell.get("id")): cell
            for cell in cells
            if isinstance(cell, dict) and cell.get("id")
        }
    return {}


def _is_bus_component(component: Any) -> bool:
    if not isinstance(component, dict):
        return False
    definition = str(component.get("definition") or "").lower()
    return "_newbus" in definition or definition.endswith("/bus")


def _component_name(component_id: str, component: Any) -> str:
    if isinstance(component, dict):
        args = component.get("args")
        if isinstance(args, dict):
            name = _source_text(args.get("Name"))
            if name:
                return name
        name = _source_text(component.get("label"))
        if name:
            return name
    return component_id


def _fault_bus_from_topology(
    model_json: dict[str, Any],
    component_json: dict[str, Any],
    faults: dict[str, Any] | None,
) -> dict[str, Any]:
    """Resolve the bus attached to an active fault from diagram connectivity."""
    cells = _diagram_cells(model_json)
    if isinstance(faults, dict) and "active" in faults:
        active_faults = faults.get("active", [])
    elif isinstance(faults, dict):
        active_faults = [faults]
    else:
        active_faults = []
    fault_ids = {str(fault.get("id")) for fault in active_faults if fault.get("id")}
    if not fault_ids:
        return {"bus": None, "component_id": None, "edge_id": None}

    bus_candidates: list[dict[str, Any]] = []
    for edge_id, edge in cells.items():
        if not isinstance(edge, dict) or edge.get("shape") != "diagram-edge":
            continue
        endpoints = (edge.get("source", {}), edge.get("target", {}))
        endpoint_ids = [
            str(endpoint.get("cell"))
            for endpoint in endpoints
            if isinstance(endpoint, dict) and endpoint.get("cell")
        ]
        fault_endpoint = next((item for item in endpoint_ids if item in fault_ids), None)
        if fault_endpoint is None:
            continue
        other_ids = [item for item in endpoint_ids if item != fault_endpoint]
        for other_id in other_ids:
            component = component_json.get(other_id) or cells.get(other_id)
            if _is_bus_component(component):
                bus_candidates.append(
                    {
                        "bus": _component_name(other_id, component),
                        "component_id": other_id,
                        "edge_id": str(edge_id),
                    }
                )

    unique = {
        (item["bus"], item["component_id"]): item
        for item in bus_candidates
        if item.get("bus")
    }
    if len(unique) == 1:
        return next(iter(unique.values()))
    return {"bus": None, "component_id": None, "edge_id": None}


def _fault_bus_name(faults: dict[str, Any] | None) -> str | None:
    active_faults = (
        faults.get("active", [])
        if isinstance(faults, dict) and "active" in faults
        else [faults] if isinstance(faults, dict) else []
    )
    for fault in active_faults:
        name = str(fault.get("name") or "")
        match = re.search(r"(?:fault|故障)[_ -]?(bus\d+|母线\d+)", name, re.IGNORECASE)
        if match:
            return match.group(1).replace("母线", "Bus").replace("bus", "Bus")
        channel = str(fault.get("current_channel") or "")
        match = re.search(r"(?:fault_)?(bus\d+)", channel, re.IGNORECASE)
        if match:
            return match.group(1).replace("bus", "Bus")
    return None


def _resolve_base_voltage(
    model_json: dict[str, Any],
    component_json: dict[str, Any],
    faults: dict[str, Any],
    target_fault: dict[str, Any] | None = None,
    *, topology: dict[str, Any] | None = None,
) -> dict[str, Any]:
    target_fault = target_fault or _resolve_target_fault(faults)
    cells = {**_diagram_cells(model_json), **component_json}
    current_only = bool(target_fault and target_fault.get("fault_type") in CURRENT_ONLY_FAULTS)
    connection = resolve_connections(cells, target_fault, topology, allow_multiple_networks=current_only)
    ids = connection["component_ids"]
    variables = _diagram_variables(model_json)
    candidates = []
    for key in ids:
        bus = cells[key]
        raw = (bus.get("args") or {}).get("VBase")
        value = voltage_number(raw)
        path = f"components.{key}.args.VBase"
        if value is None and topology is not None:
            value = voltage_number(topology.get("components", {}).get('/'+key, {}).get("args", {}).get("VBase"))
            if value is not None:
                path = f"topology.components./{key}.args.VBase"
        # Existing diagram-variable support remains tied to a connected bus.
        if value is None and raw is None:
            name = _component_name(key, bus)
            match = re.fullmatch(r"Bus(\d+)", name, re.IGNORECASE)
            variable = f"Bus_{match.group(1)}_Vbase" if match else f"{name}_Vbase"
            value = voltage_number(variables.get(variable))
            if value is not None:
                path = f"revision.implements.diagram.variables.{variable}"
        if value is None and not current_only:
            raise ValueError(f"Connected fault bus {key} has no valid resolved VBase")
        if value is not None:
            candidates.append({"component_id": key, "path": path, "value_kv": value})
    if not current_only and candidates and any(not math.isclose(c["value_kv"], candidates[0]["value_kv"], rel_tol=1e-9)
                          for c in candidates[1:]):
        raise ValueError("Connected fault buses declare conflicting VBase values")
    voltage_consistent = len(candidates) == len(ids) and all(
        math.isclose(c["value_kv"], candidates[0]["value_kv"], rel_tol=1e-9) for c in candidates
    )
    chosen = candidates[0] if candidates and not connection["multiple_networks"] and voltage_consistent else None
    # A representative ID preserves the legacy shape. All equivalent buses
    # and parameter evidence are also retained; no channel is chosen by order.
    key = ids[0] if ids and not connection["multiple_networks"] else None
    bus = cells.get(key, {})
    return {
        "value_kv": chosen["value_kv"] if chosen else None,
        "source": chosen["path"] if chosen else None,
        "fault_bus": _component_name(key, bus) if key else None,
        "fault_bus_component_id": key,
        "fault_bus_component_ids": ids,
        "fault_bus_edge_id": connection["edge_ids"][0] if connection["edge_ids"] else None,
        "bus_current_channel": _source_text((bus.get("args") or {}).get("I")) if len(ids) == 1 else None,
        "bus_definition": bus.get("definition"),
        "ambiguous": False, "candidates": candidates, "connection": connection,
        "connection_basis": connection["connection_basis"],
    }


def _declared_current_channel_sources(
    faults: dict[str, Any],
    resolution: dict[str, Any],
    target_fault: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Return only current channels explicitly declared by the fault or bus."""
    sources: list[dict[str, Any]] = []
    active_faults = [target_fault] if target_fault else faults.get("active", [])
    for fault in active_faults:
        channel = _source_text(fault.get("current_channel"))
        if channel:
            sources.append(
                {
                    "kind": "fault_element",
                    "component_id": fault.get("id"),
                    "definition": fault.get("definition"),
                    "parameter_key": "I",
                    "channel": channel,
                    "source": f"components.{fault.get('id')}.args.I",
                }
            )
    bus_channel = _source_text(resolution.get("bus_current_channel"))
    bus_component_id = resolution.get("fault_bus_component_id")
    if bus_channel and bus_component_id:
        sources.append(
            {
                "kind": "fault_bus",
                "component_id": bus_component_id,
                "definition": resolution.get("bus_definition"),
                "parameter_key": "I",
                "channel": bus_channel,
                "source": f"components.{bus_component_id}.args.I",
            }
        )
    return sources


def _resolve_declared_current_units(
    sources: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Attach unit evidence to usable current sources before EMT starts."""
    cache: dict[tuple[str, str], dict[str, Any]] = {}
    resolved: list[dict[str, Any]] = []
    failures: list[dict[str, Any]] = []
    for source in sources:
        definition = str(source.get("definition") or "").strip()
        parameter_key = str(source.get("parameter_key") or "I").strip()
        if not definition:
            failures.append(
                {
                    "component_id": source.get("component_id"),
                    "channel": source.get("channel"),
                    "error": "The current source has no component definition RID",
                }
            )
            continue
        cache_key = (definition, parameter_key)
        try:
            metadata = cache.get(cache_key)
            if metadata is None:
                metadata = resolve_current_parameter_metadata(definition, parameter_key)
                cache[cache_key] = metadata
            resolved.append({**source, "current_unit": dict(metadata)})
        except Exception as exc:
            failures.append(
                {
                    "component_id": source.get("component_id"),
                    "definition": definition,
                    "parameter_key": parameter_key,
                    "channel": source.get("channel"),
                    "error_type": type(exc).__name__,
                    "error": str(exc),
                }
            )
    return resolved, failures


def inspect_model(
    model,
    *,
    target_fault_id: str | None = None,
    max_component_summary: int = 200,
) -> dict[str, Any]:
    """Read the model JSON and diagram components into a safe analysis snapshot."""
    model_json = _json_safe(model.toJSON())
    components = model.getAllComponents()
    component_json = {
        str(component_id): _json_safe(component.toJSON())
        for component_id, component in components.items()
    }
    revision = model_json.get("revision", {}) if isinstance(model_json, dict) else {}
    faults = _fault_context(component_json)
    if target_fault_id is None and len(faults["active"]) == 1 and (
        faults["active"][0]["fault_type"] == "single_branch_event"
    ):
        raise ValueError("Specify the branch event explicitly; confirm whether it is a short circuit or a load change")
    target_fault = _resolve_target_fault(faults, target_fault_id)
    if target_fault and (target_fault["fault_type"] == "unresolved_fault_type"
                         or not target_fault["component_enabled_verified"]):
        raise ValueError(f"Resolve the fault type and enabled state of {target_fault['id']} before EMT analysis")
    topology, topology_evidence = current_topology(model) if target_fault else (None, None)
    voltage_resolution = _resolve_base_voltage(
        model_json, component_json, faults, target_fault, topology=topology
    )
    voltage_resolution["topology_evidence"] = topology_evidence
    if target_fault:
        terminal_connection = voltage_resolution["connection"]["terminal_connection"]
        if target_fault["fault_type"] in CURRENT_ONLY_FAULTS and (
            not terminal_connection["all_terminals_resolved"]
            or len(set(terminal_connection["terminal_nodes"].values())) != 2
        ):
            raise ValueError(f"Resolve both distinct electrical terminals of {target_fault['id']} before EMT analysis")
        target_fault["terminal_connection"] = terminal_connection
        if target_fault["fault_type"] in {"single_phase_fault", "two_phase_fault"}:
            target_fault["fault_connection_type"] = (
                "phase_to_ground" if target_fault["fault_type"] == "single_phase_fault" else "two_phases_to_ground"
            ) if terminal_connection["grounded_terminals"] else "ground_not_verified"
    declared_current_sources = _declared_current_channel_sources(
        faults, voltage_resolution, target_fault
    )
    resolved_current_sources, current_unit_failures = _resolve_declared_current_units(
        declared_current_sources
    )
    return {
        "model": {
            "name": getattr(model, "name", ""),
            "rid": getattr(model, "rid", ""),
        },
        "revision": {
            "version": revision.get("version") if isinstance(revision, dict) else None,
            "parameters": revision.get("parameters", []) if isinstance(revision, dict) else [],
        },
        "context": _json_safe(getattr(model, "context", {})),
        "jobs": _json_safe(getattr(model, "jobs", [])),
        "configs": _json_safe(getattr(model, "configs", [])),
        "component_count": len(component_json),
        "component_ids": list(component_json)[:max_component_summary],
        "component_summary": [
            {
                "id": component_id,
                "definition": data.get("definition") if isinstance(data, dict) else None,
                "label": data.get("label") if isinstance(data, dict) else None,
                "args": data.get("args") if isinstance(data, dict) else None,
            }
            for component_id, data in list(component_json.items())[:max_component_summary]
        ],
        "voltage_candidates": voltage_resolution["candidates"],
        "voltage_resolution": voltage_resolution,
        "declared_current_sources": resolved_current_sources,
        "declared_current_source_candidates": declared_current_sources,
        "current_unit_resolution_failures": current_unit_failures,
        "faults": faults,
        "target_fault": target_fault,
        "model_json": model_json,
        "components": component_json,
        "provenance": {
            "model": "CloudPSS SDK Model.toJSON()",
            "components": "CloudPSS SDK Model.getAllComponents()",
        },
    }


def _default_analysis_config(snapshot: dict[str, Any]) -> dict[str, Any]:
    resolution = snapshot.get("voltage_resolution", {})
    base_voltage = resolution.get("value_kv")
    target_fault = snapshot.get("target_fault") or _resolve_target_fault(snapshot.get("faults", {})) or {}
    current_only = target_fault.get("fault_type") in CURRENT_ONLY_FAULTS
    if not current_only and base_voltage is None and resolution.get("ambiguous"):
        raise ValueError(
            "The model has multiple possible base voltages and none is tied to the active fault; "
            "resolve the actual connected fault bus before analysis."
        )
    if not current_only and base_voltage is None:
        raise ValueError(
            "No model-derived base voltage is available for the active fault; "
            "the active fault bus must expose VBase."
        )
    simulation_window = _simulation_window(snapshot)
    fault_window = _active_fault_window(snapshot, target_fault)
    if fault_window is None:
        raise ValueError(
            "No valid fault start/end time is available for the active fault; "
            "the fault component must define fs and fe."
        )
    active_fault = (
        target_fault
        if _number(target_fault.get("start_time_s")) is not None
        and _number(target_fault.get("end_time_s")) is not None
        else None
    )
    analysis: dict[str, Any] = {
        "base_voltage_kv": base_voltage,
        "base_voltage_source": resolution.get("source"),
        "fault_bus": resolution.get("fault_bus"),
        "target_fault_id": target_fault.get("id"),
        "fault_type": active_fault.get("fault_type") if active_fault else None,
        "fault_type_code": target_fault.get("fault_type_code"),
        "fault_phases": target_fault.get("fault_phases", []),
        "fault_connection_type": target_fault.get("fault_connection_type"),
        "terminal_connection": target_fault.get("terminal_connection"),
        "declared_current_sources": snapshot.get("declared_current_sources", []),
        "fault_current_channel": target_fault.get("current_channel"),
        "calibration_scale": 1.0,
        "min_samples": 128,
        "steady_fault_trim_fraction": 0.2,
    }
    if simulation_window:
        analysis["analysis_window"] = simulation_window
    if fault_window:
        analysis["fault_window"] = fault_window
        if simulation_window:
            analysis["prefault_window"] = [simulation_window[0], fault_window[0]]
            analysis["postfault_window"] = [fault_window[1], simulation_window[1]]
    return {
        "analysis": analysis,
        "channels": {"auto_max_channels": 3},
        "thevenin": {"enabled": True},
    }


def _merge_analysis_config(
    config: dict[str, Any] | None,
    snapshot: dict[str, Any],
) -> dict[str, Any]:
    """Merge user options while protecting model-derived electrical parameters."""
    resolution = snapshot.get("voltage_resolution", {})
    model_voltage = _optional_float(resolution.get("value_kv"))
    defaults = _default_analysis_config(snapshot)
    if config is None:
        return defaults
    if config.get("output"):
        raise ValueError(
            "config.output is not supported; PromptToApp retrieves CloudPSS results by task_id"
        )

    supplied_analysis = config.get("analysis", {})
    supplied_channels = config.get("channels", {})
    supplied_thevenin = config.get("thevenin", {})
    if not all(
        isinstance(value, dict)
        for value in (supplied_analysis, supplied_channels, supplied_thevenin)
    ):
        raise ValueError("analysis, channels, and thevenin options must be objects")
    if "current_scale" in supplied_analysis:
        raise ValueError(
            "analysis.current_scale is no longer accepted; current-unit conversion is resolved "
            "from CloudPSS component metadata. Use analysis.calibration_scale only for an "
            "explicit additional calibration."
        )
    if supplied_channels.get("current"):
        raise ValueError(
            "channels.current is not accepted as a substitute for model-declared "
            "fault or fault-bus current channels. Configure the CloudPSS model first."
        )
    if supplied_channels.get("voltage") or supplied_channels.get("generic"):
        raise ValueError(
            "channels.voltage and channels.generic cannot be analyzed as current; "
            "use channels.equivalent_pairs for power/voltage estimation."
        )

    merged = {
        "analysis": {**defaults.get("analysis", {}), **supplied_analysis},
        "channels": {**defaults.get("channels", {}), **supplied_channels},
        "thevenin": {**defaults.get("thevenin", {}), **supplied_thevenin},
    }
    if "fault_window" in supplied_analysis and "steady_fault_window" not in supplied_analysis:
        merged["analysis"]["steady_fault_window"] = list(
            _steady_fault_window(
                supplied_analysis["fault_window"],
                float(merged["analysis"].get("steady_fault_trim_fraction", 0.2)),
            )
        )
    merged["analysis"]["declared_current_sources"] = defaults["analysis"]["declared_current_sources"]
    merged["analysis"]["_steady_fault_window_explicit"] = (
        supplied_analysis.get("steady_fault_window") is not None
    )
    if snapshot.get("target_fault"):
        merged["analysis"]["target_fault_id"] = snapshot["target_fault"].get("id")
    for key in ("fault_type", "fault_type_code", "fault_phases", "fault_connection_type", "terminal_connection"):
        merged["analysis"][key] = defaults["analysis"][key]
    supplied_voltage = _optional_float(
        supplied_analysis.get("base_voltage_kv", supplied_analysis.get("base_voltage"))
    )
    if model_voltage is not None:
        if supplied_voltage is not None and not math.isclose(
            supplied_voltage, model_voltage, rel_tol=1e-9, abs_tol=1e-9
        ):
            merged["analysis"]["requested_base_voltage_kv"] = supplied_voltage
            merged["analysis"]["base_voltage_conflict"] = {
                "requested_kv": supplied_voltage,
                "model_kv": model_voltage,
                "model_source": resolution.get("source"),
                "resolution": "model_value_used",
            }
        merged["analysis"]["base_voltage_kv"] = model_voltage
        merged["analysis"]["base_voltage_source"] = resolution.get("source")
        merged["analysis"]["fault_bus"] = resolution.get("fault_bus")
    else:
        merged["analysis"]["base_voltage_kv"] = None
    return merged


def _validate_window_order(analysis, window):
    outer = analysis.get("analysis_window") or window
    if not all(analysis.get(k) for k in ("fault_window", "prefault_window", "postfault_window")):
        raise ValueError("Required event windows cannot be empty")
    fault = analysis["fault_window"]
    _steady_fault_window(fault, float(analysis.get("steady_fault_trim_fraction", 0.2)))
    for key in ("prefault_window", "fault_window", "postfault_window", "steady_fault_window"):
        bounds = analysis.get(key)
        parent = fault if key == "steady_fault_window" else outer
        if bounds and not parent[0] <= bounds[0] < bounds[1] <= parent[1]:
            raise ValueError(f"{key} must be inside {parent}")
    if analysis["prefault_window"][1] > fault[0] or fault[1] > analysis["postfault_window"][0]:
        raise ValueError("Pre-fault, fault and post-fault windows must be ordered without overlap")


def _validate_analysis_channel_prerequisites(
    snapshot: dict[str, Any],
    resolved_config: dict[str, Any],
) -> None:
    """Require model-declared current channels unless equivalent mode is explicit."""
    declared_sources = snapshot.get("declared_current_sources", [])
    candidates = snapshot.get("declared_current_source_candidates", [])
    equivalent_pairs = resolved_config.get("channels", {}).get("equivalent_pairs", [])
    _check_equivalent_fault(resolved_config["analysis"].get("fault_type"), equivalent_pairs)
    _channel_selection(resolved_config["channels"], declared_sources)
    if declared_sources or equivalent_pairs:
        return
    fault_bus = snapshot.get("voltage_resolution", {}).get("fault_bus")
    failures = snapshot.get("current_unit_resolution_failures", [])
    failure_text = "; ".join(
        str(item.get("error") or "unit metadata unavailable")
        for item in failures
        if isinstance(item, dict)
    )
    if candidates:
        raise RuntimeError(
            "A model-declared current channel exists, but its unit metadata could not be verified. "
            f"Fault bus {fault_bus!r}. {failure_text or 'Resolve the current unit metadata before retrying.'}"
        )
    raise RuntimeError(
        "No model-declared current channel was found for the active fault or fault bus. "
        f"Fault bus {fault_bus!r}. Configure a fault or fault-bus current channel."
    )


def _simulation_window(snapshot: dict[str, Any]) -> list[float] | None:
    jobs = snapshot.get("jobs", [])
    index = snapshot.get("selected_job_index")
    for job in (jobs if index is None else [jobs[index]]):
        if not isinstance(job, dict) or "emt" not in str(job.get("rid", "")).lower():
            continue
        args = job.get("args", {})
        if not isinstance(args, dict):
            continue
        start = _source_number(args.get("begin_time"))
        end = _source_number(args.get("end_time"))
        if start is not None and end is not None and math.isfinite(start) and math.isfinite(end) and end > start:
            return [start, end]
    return None


def _active_fault_window(
    snapshot: dict[str, Any], target_fault: dict[str, Any] | None = None
) -> list[float] | None:
    active_faults = (
        [target_fault]
        if target_fault
        else snapshot.get("faults", {}).get("active", [])
    )
    for fault in active_faults:
        start = _number(fault.get("start_time_s"))
        end = _number(fault.get("end_time_s"))
        if start is not None and end is not None and end > start:
            return [start, end]
    return None


def _collect_all_waveform_traces(result) -> list[dict[str, Any]]:
    """Read every raw channel returned by CloudPSS without applying analysis scaling."""
    traces: list[dict[str, Any]] = []
    for plot_index, plot in enumerate(result.getPlots()):
        plot_name = _plot_name(plot, plot_index)
        for channel_name in result.getPlotChannelNames(plot_index):
            data = result.getPlotChannelData(plot_index, channel_name)
            if not data:
                continue
            x_values = [float(value) for value in data.get("x", [])]
            y_values = [float(value) for value in data.get("y", [])]
            if len(x_values) != len(y_values):
                raise ValueError(
                    f"Waveform channel has mismatched time/value lengths: {channel_name}"
                )
            if not x_values:
                continue
            traces.append(
                {
                    "channel": str(channel_name),
                    "plot_index": plot_index,
                    "plot": plot_name,
                    "source": "CloudPSS EMTResult.getPlotChannelData",
                    "trace": {"x": x_values, "y": y_values},
                }
            )
    return traces


def _analysis_waveform_traces(result, result_data: dict[str, Any]) -> list[dict[str, Any]]:
    """Rebuild the exact current traces used by deterministic analysis for CSV export."""
    analysis_config = result_data["analysis"]
    traces: list[dict[str, Any]] = []
    for row in result_data["channels"]:
        if row["kind"] == "current":
            _, _, trace = _find_trace(result, row["channel"])
            traces.append(
                {
                    "channel": row["channel"],
                    "source": "CloudPSS EMTResult.getPlotChannelData",
                    "trace": {
                        "x": list(trace["x"]),
                        "y": [
                            value * row["unit"]["effective_current_scale"]
                            for value in trace["y"]
                        ],
                    },
                }
            )
            continue

        source_channels = row["source_channels"]
        _, _, power_trace = _find_trace(result, source_channels["power"])
        _, _, voltage_trace = _find_trace(result, source_channels["voltage"])
        equivalent_trace = _equivalent_current_trace(
            power_trace,
            voltage_trace,
            power_scale_mw=analysis_config["power_scale_mw"],
            voltage_scale_pu=analysis_config["voltage_scale_pu"],
            base_voltage_kv=analysis_config["base_voltage_kv"],
            nominal_voltage_pu=analysis_config["nominal_voltage_pu"],
        )
        traces.append(
            {
                "channel": row["channel"],
                "source": (
                    "derived from CloudPSS EMTResult.getPlotChannelData "
                    "(power/voltage equivalent current)"
                ),
                "trace": equivalent_trace,
            }
        )
    return traces


def _write_waveform_csv(path: Path, traces: list[dict[str, Any]]) -> dict[str, Any]:
    """Write selected analysis channels to one CSV using their shared time axis."""
    if not traces:
        raise ValueError("No waveform traces are available for CSV export")
    channel_names = [str(item["channel"]) for item in traces]
    if len(set(channel_names)) != len(channel_names):
        raise ValueError("Waveform channel names must be unique")
    time_values = [float(value) for value in traces[0]["trace"]["x"]]
    if len(time_values) < 2:
        raise ValueError("Waveform must contain at least two samples")
    _validate_time_axis(time_values)

    value_columns: list[list[float]] = []
    for item in traces:
        x_values = [float(value) for value in item["trace"]["x"]]
        y_values = [float(value) for value in item["trace"]["y"]]
        if len(y_values) != len(time_values) or any(
            not math.isfinite(value) for value in y_values
        ):
            raise ValueError(f"Invalid waveform values for channel: {item['channel']}")
        if len(x_values) != len(time_values) or any(
            not math.isclose(left, right, rel_tol=0.0, abs_tol=1e-9)
            for left, right in zip(x_values, time_values)
        ):
            raise ValueError(
                "Selected waveform channels do not share the same time axis; "
                "refusing to interpolate silently"
            )
        value_columns.append(y_values)

    with path.open("w", newline="", encoding="utf-8") as csv_file:
        writer = csv.writer(csv_file)
        writer.writerow(["time", *channel_names])
        for index, time_value in enumerate(time_values):
            writer.writerow([time_value, *(values[index] for values in value_columns)])
    return {
        "path": path.name,
        "channels": channel_names,
        "sample_count": len(time_values),
        "time_start_s": time_values[0],
        "time_end_s": time_values[-1],
        "time_unit": "s",
        "value_unit": "kA",
        "normalized": True,
    }


def _write_raw_channel_csvs(
    output_dir: Path,
    directory_name: str,
    traces: list[dict[str, Any]],
    known_units: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Write one unscaled CSV for every channel in the CloudPSS EMT result."""
    raw_dir = output_dir / directory_name
    raw_dir.mkdir(parents=True, exist_ok=True)
    used_names: set[str] = set()
    channel_files: list[dict[str, Any]] = []
    for item in traces:
        channel_name = str(item["channel"])
        filename = _safe_channel_filename(channel_name)
        if filename in used_names:
            stem, suffix = Path(filename).stem, Path(filename).suffix
            filename = f"{stem}__plot_{int(item['plot_index'])}{suffix}"
            duplicate_index = 2
            while filename in used_names:
                filename = (
                    f"{stem}__plot_{int(item['plot_index'])}_{duplicate_index}{suffix}"
                )
                duplicate_index += 1
        used_names.add(filename)

        time_values = [float(value) for value in item["trace"]["x"]]
        value_values = [float(value) for value in item["trace"]["y"]]
        if len(time_values) != len(value_values):
            raise ValueError(
                f"Waveform channel has mismatched time/value lengths: {channel_name}"
            )
        path = raw_dir / filename
        with path.open("w", newline="", encoding="utf-8") as csv_file:
            writer = csv.writer(csv_file)
            writer.writerow(["time", channel_name])
            writer.writerows(zip(time_values, value_values))
        channel_files.append(
            {
                "channel": channel_name,
                "plot_index": int(item["plot_index"]),
                "plot": str(item["plot"]),
                "sample_count": len(time_values),
                "csv_path": f"{directory_name}/{filename}",
                "unit": copy.deepcopy((known_units or {}).get(channel_name)),
            }
        )
    metadata = {
        "directory": directory_name,
        "channel_count": len(channel_files),
        "normalized": False,
        "channels": channel_files,
    }
    _write_json(raw_dir / "index.json", metadata)
    metadata["index"] = f"{directory_name}/index.json"
    return metadata


def _write_summary_csv(path: Path, result_data: dict[str, Any]) -> dict[str, Any]:
    """Write one compact metrics row per analyzed current channel."""
    headers = [
        "channel",
        "method",
        "component_id",
        "definition_rid",
        "raw_current_unit",
        "unit_source",
        "unit_scale_to_ka",
        "calibration_scale",
        "effective_current_scale",
        "peak_current_ka",
        "fault_rms_current_ka",
        "steady_fault_rms_current_ka",
        "postfault_rms_current_ka",
        "short_circuit_capacity_mva",
        "steady_fault_short_circuit_capacity_mva",
        "z_th_ohm",
        "z_th_pu",
        "scr",
        "escr",
        "grid_strength",
    ]
    rows: list[list[Any]] = []
    for channel in result_data.get("channels", []):
        analysis = channel.get("analysis", {})
        unit = channel.get("unit", {})
        source = channel.get("source", {})
        thevenin = analysis.get("thevenin", {})
        rows.append(
            [
                channel.get("channel"),
                analysis.get("method"),
                source.get("component_id"),
                unit.get("definition_rid") or source.get("definition"),
                unit.get("raw_unit"),
                unit.get("unit_source"),
                unit.get("unit_scale_to_ka"),
                unit.get("calibration_scale"),
                unit.get("effective_current_scale"),
                analysis.get("peak_current"),
                analysis.get("fault_rms_current"),
                analysis.get("steady_fault_rms_current"),
                analysis.get("postfault_rms_current"),
                analysis.get("short_circuit_mva"),
                analysis.get("steady_fault_short_circuit_mva"),
                (thevenin.get("z_th_ohm") or {}).get("magnitude"),
                (thevenin.get("z_th_pu") or {}).get("magnitude"),
                thevenin.get("scr"),
                thevenin.get("escr"),
                thevenin.get("grid_strength"),
            ]
        )
    with path.open("w", newline="", encoding="utf-8-sig") as csv_file:
        writer = csv.writer(csv_file)
        writer.writerow(headers)
        writer.writerows(rows)
    return {"path": path.name, "row_count": len(rows), "columns": headers}


def _markdown_value(value: Any, unit: str = "") -> str:
    if value is None:
        return "n/a"
    if isinstance(value, float):
        text = f"{value:.6g}"
    else:
        text = str(value)
    return f"{text} {unit}".strip().replace("|", "\\|")


def _write_analysis_markdown(path: Path, result_data: dict[str, Any]) -> dict[str, Any]:
    """Write the human-readable evidence report consumed by downstream tooling."""
    analysis = result_data.get("analysis", {})
    summary = result_data.get("summary", {})
    windows = []
    for label, key in (
        ("全分析窗", "analysis_window"),
        ("故障窗", "fault_window"),
        ("故障子窗", "steady_fault_window"),
    ):
        bounds = analysis.get(key)
        if bounds is not None:
            windows.append(f"- {label} {bounds[0]:g}–{bounds[1]:g} s")
    lines = [
        "# 短路电流分析报告",
        "",
        "## 分析对象",
        "",
        f"- 模型：`{result_data.get('model_rid') or result_data.get('model') or 'n/a'}`",
        f"- CloudPSS 仿真任务：`{result_data.get('task_id') or 'n/a'}`",
        f"- 目标故障：`{analysis.get('target_fault_id') or 'n/a'}`",
        f"- 元件故障类型：`{analysis.get('fault_type') or 'n/a'}`",
        f"- 元件选中相别：{', '.join(analysis.get('fault_phases') or []) or 'n/a'}",
        f"- 故障端点接法：`{analysis.get('fault_connection_type') or 'n/a'}`",
        f"- 故障母线：`{analysis.get('fault_bus') or 'n/a'}`",
        f"- 基准线电压：{_markdown_value(analysis.get('base_voltage_kv'), 'kV')}",
        "- 分析电流统一单位：`kA`",
        *windows,
        "",
        "## 汇总结论",
        "",
        f"- 分析通道数量：{summary.get('channel_count', 0)}",
        f"- 全分析窗最大采样峰值：{_markdown_value(summary.get('max_peak_current'), 'kA')}",
        f"- 故障窗最大采样峰值：{_markdown_value(summary.get('max_fault_peak_current'), 'kA')}",
        f"- 最大故障窗总 RMS：{_markdown_value(summary.get('max_fault_rms_current'), 'kA')}",
        f"- 最大故障子窗总 RMS：{_markdown_value(summary.get('max_steady_fault_rms_current'), 'kA')}",
        f"- 最大三相近似短路容量：{_markdown_value(summary.get('max_short_circuit_mva'), 'MVA')}",
        f"- 最小 SCR：{_markdown_value(summary.get('min_scr'))}",
        f"- 最小 ESCR：{_markdown_value(summary.get('min_escr'))}",
        f"- 最弱电网等级：`{summary.get('worst_grid_strength') or 'not_assessed'}`",
        "",
        "## 通道指标",
        "",
        "| 通道 | 原始单位 | 单位依据 | 全分析窗采样峰值 (kA) | 故障窗采样峰值 (kA) | 故障窗总 RMS (kA) | 故障子窗总 RMS (kA) | 三相近似容量 (MVA) | SCR | ESCR | 测点或估算输入 | 换算至 kA 的系数 |",
        "| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- | ---: |",
    ]
    for channel in result_data.get("channels", []):
        metrics = channel.get("analysis", {})
        unit = channel.get("unit", {})
        thevenin = metrics.get("thevenin", {})
        source = channel.get("source") or {}
        inputs = channel.get("source_channels") or {}
        measurement = source.get("source")
        if inputs:
            measurement = f"功率/电压估算，输入 {inputs.get('power')}、{inputs.get('voltage')}"
        cells = [
            channel.get("channel"),
            unit.get("raw_unit"),
            unit.get("unit_source"),
            metrics.get("peak_current"),
            metrics.get("fault_peak_current"),
            metrics.get("fault_rms_current"),
            metrics.get("steady_fault_rms_current"),
            metrics.get("short_circuit_mva"),
            thevenin.get("scr"),
            thevenin.get("escr"),
            measurement,
            unit.get("effective_current_scale"),
        ]
        lines.append("| " + " | ".join(_markdown_value(value) for value in cells) + " |")
    lines.extend(["", "## 直接电流样点复核", "",
                  "以下积分仅覆盖故障窗首尾样点，未外推到开关边界。波峰因数不能单独确定直流偏置或初始对称电流。"])
    for channel in result_data.get("channels", []):
        m = channel["analysis"]
        if "sample_i2t_ka2_s" in m:
            lines.append(
                f"- {channel['channel']}：子窗实际样点 {m['steady_fault_window_start']}–"
                f"{m['steady_fault_window_end']} s；故障窗波峰因数 {_markdown_value(m['fault_crest_factor'])}，"
                f"积分跨度 {m['sample_duration_s']:.9g} s，"
                f"样点积分 {m['sample_i2t_ka2_s']:.9g} kA²·s，"
                f"该跨度热等效电流 {m['sample_thermal_equivalent_ka']:.9g} kA。"
            )
    lines.extend(
        [
            "",
            "## Thevenin Equivalent and SCR",
            "",
            f"- 最小戴维南标幺阻抗、SCR 和 ESCR 以各通道计算结果及 `summary.csv` 为准。",
            f"- 当前最弱电网等级：`{summary.get('worst_grid_strength') or 'not_assessed'}`。",
            "",
            "## 方法与限制",
            "",
            "- 直接电流通道的原始单位来自 CloudPSS 元件定义。表中换算系数包含明确指定的额外校准（如有）。",
            "- `waveform.csv` 保存参与分析的标准化电流；`raw_waveforms/` 保存 CloudPSS 原始数值。",
            "- 全分析窗和故障窗采样峰值分别取各窗内样点的最大绝对值。故障窗总 RMS 为窗内样点平方均值的平方根，包含直流分量的贡献。子窗总 RMS 使用相同算法。",
            "- 短路容量采用三相近似 `Ssc = √3 × Vll(kV) × I(kA)`。",
            "- 单相、两相及单支路事件按实际采样通道分析。接地形式以端点拓扑为依据，通道相序需要独立量测证据。",
            "- SCR/ESCR 与戴维南等值属于工程初筛，不替代设备校核级短路计算和并网专题研究。",
            "",
            "## 国标指标口径",
            "",
            "GB/T 15544.1-2023 第 1 章适用于额定 50 Hz 三相交流系统的平衡和不平衡短路。实际应用还须核对接地方式等条件，例如中性点不接地或谐振接地系统的一处单相接地故障超出该章范围。",
            "",
            "| 国标计算量 | 取值口径 | 本报告 |",
            "| --- | --- | --- |",
            "| 对称短路电流初始值 I″k（3.5、第 7 章） | 短路初始状态下预期电流的对称交流分量有效值。 | 需另行计算 |",
            "| 短路电流峰值 iₚ（3.8、第 8 章） | 预期短路电流的最大可能瞬时值。 | 需另行计算 |",
            "| 对称开断电流 I_b（3.9、第 9 章） | 开关第一对触头分断瞬间对应一个周期内的对称交流分量有效值。 | 需另行计算 |",
            "",
            "[GB/T 15544.1-2023 官方条目](https://openstd.samr.gov.cn/bzgk/gb/newGbInfo?hcno=D86399BB0989F89A79B6CACBB666DA09)",
            "",
        ]
    )
    path.write_text("\n".join(lines), encoding="utf-8")
    return {"path": path.name, "channel_count": len(result_data.get("channels", []))}


def _write_waveform_summary(path: Path, result_data: dict[str, Any]) -> dict[str, Any]:
    payload = {
        "task_id": result_data.get("task_id"),
        "time_unit": "s",
        "value_unit": "kA",
        "normalized": True,
        "channels": [
            {
                "channel": row.get("channel"),
                "method": row.get("analysis", {}).get("method"),
                "sample_count": row.get("analysis", {}).get("sample_count"),
                "time_start_s": row.get("analysis", {}).get("t_start"),
                "time_end_s": row.get("analysis", {}).get("t_end"),
                "min_current_ka": row.get("analysis", {}).get("min_current"),
                "max_current_ka": row.get("analysis", {}).get("max_current"),
                "peak_current_ka": row.get("analysis", {}).get("peak_current"),
                "raw_unit": row.get("unit", {}).get("raw_unit"),
                "unit_source": row.get("unit", {}).get("unit_source"),
            }
            for row in result_data.get("channels", [])
        ],
    }
    _write_json(path, payload)
    return {"path": path.name, "channel_count": len(payload["channels"])}


def _write_analysis_code_snapshot(
    path: Path,
    *,
    source: str,
    resolved_config: dict[str, Any],
    workspace_handoff: str | Path | None = None,
) -> dict[str, Any]:
    """Write one self-contained source snapshot without waveforms or credentials."""
    runtime_path = Path(__file__).resolve()
    metadata_path = runtime_path.with_name("component_metadata.py")
    if not metadata_path.is_file():
        content = runtime_path.read_text(encoding="utf-8")
        path.write_text(content, encoding="utf-8")
        return {
            "path": path.name,
            "sha256": hashlib.sha256(content.encode("utf-8")).hexdigest(),
            "self_contained": True,
        }
    metadata_source = metadata_path.read_text(encoding="utf-8")
    runtime_source = runtime_path.read_text(encoding="utf-8")
    metadata_source = metadata_source.replace("from __future__ import annotations\n", "", 1)
    runtime_source = runtime_source.replace("from __future__ import annotations\n", "", 1)
    runtime_source = runtime_source.replace(
        "from .component_metadata import resolve_current_parameter_metadata\n", "", 1
    )
    runtime_source = runtime_source.replace(
        "from .connection_resolution import current_topology, resolve as resolve_connections, number as voltage_number\n", "", 1
    )
    connection_source = runtime_path.with_name("connection_resolution.py").read_text(encoding="utf-8")
    connection_source += "\nresolve_connections = resolve\nvoltage_number = number\n"
    invocation = "" if workspace_handoff else (
        "\n\nif __name__ == '__main__':\n"
        f"    _REPRODUCTION_SOURCE = {source!r}\n"
        f"    _REPRODUCTION_CONFIG = json.loads({json.dumps(resolved_config, ensure_ascii=False)!r})\n"
        "    print(json.dumps(analyze_model_from_source(_REPRODUCTION_SOURCE, config=_REPRODUCTION_CONFIG), "
        "ensure_ascii=False, indent=2))\n"
    )
    content = (
        '"""Complete short-circuit analysis implementation snapshot for this task.\n\n'
        "Waveform samples and authentication credentials are intentionally not embedded.\n"
        '"""\nfrom __future__ import annotations\n\n'
        + metadata_source
        + "\n\n" + connection_source
        + "\n\n"
        + runtime_source
        + invocation
    )
    path.write_text(content, encoding="utf-8")
    digest = hashlib.sha256(content.encode("utf-8")).hexdigest()
    return {"path": path.name, "sha256": digest, "self_contained": True}


def select_emt_schemes(model, job_index=None, config_index=None):
    jobs = {index: job for index, job in enumerate(model.jobs) if job["rid"] in EMT_FUNCTIONS}
    if job_index is None:
        current = model.context.get("currentJob")
        if type(current) is int and current in jobs:
            job_index = current
        elif len(jobs) == 1:
            job_index = next(iter(jobs))
        else:
            raise ValueError(f"Select an EMT job index from {list(jobs)}")
    if type(job_index) is not int or job_index not in jobs:
        raise ValueError(f"Select an EMT job index from {list(jobs)}")
    if config_index is None:
        config_index = model.context.get("currentConfig", 0 if len(model.configs) == 1 else None)
    if type(config_index) is not int or not 0 <= config_index < len(model.configs):
        raise ValueError("Select a valid parameter scheme index")
    return {"job_index": job_index, "config_index": config_index}


@contextmanager
def _publication_lock(path):
    # Kernel locks are released even if the worker exits during publication.
    with path.open("a+b") as stream:
        if os.name == "nt":
            import msvcrt
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def write_analysis_artifacts(model, job, resolved_config, snapshot, output_directory, progress, *, recovered=False):
    """Publish task.json last. A partial attempt never replaces a complete result."""
    task_id = _task_id_from_job(job)
    target = output_directory / _safe_path_part(task_id, "task")
    if complete_artifacts(target, task_id):
        return {"task_id": task_id}
    with TemporaryDirectory(dir=output_directory) as temporary:
        root = Path(temporary)
        _generate_artifacts(model, job, resolved_config, snapshot, root, progress, recovered=recovered)
        staged = root / target.name
        if not complete_artifacts(staged, task_id):
            raise RuntimeError("Incomplete staged analysis")
        target.mkdir(exist_ok=True)
        # The exclusive lock is held only during publication, never during remote reads.
        with _publication_lock(target / ".publishing"):
            if complete_artifacts(target, task_id):
                return {"task_id": task_id}
            marker = target / "task.json"
            if marker.exists():
                marker.rename(target / f"partial-{uuid4().hex}.json")
            for path in staged.rglob("*"):
                if path.is_file() and path != staged / "task.json":
                    destination = target / path.relative_to(staged)
                    destination.parent.mkdir(exist_ok=True)
                    path.replace(destination)
            (staged / "task.json").replace(marker)
    return {"task_id": task_id}


def complete_artifacts(directory, task_id):
    try:
        def read(name):
            return json.loads((directory / name).read_bytes())

        marker = read("task.json")
        if marker["task_id"] != task_id or marker["status"] != "complete":
            return False
        if read("analysis_result.json")["task_id"] != task_id:
            return False
        index = read("raw_waveforms/index.json")
        files = ["model_parameters.json", "waveform.csv", "waveform_summary.json",
             "summary.csv", "analysis_report.md", "analysis_code.py"]
        files.extend(row["csv_path"] for row in index["channels"])
        return len(index["channels"]) == index["channel_count"] and all(
            (directory / name).is_file() and (directory / name).stat().st_size for name in files
        )
    except (OSError, ValueError, KeyError, TypeError):
        return False


def _generate_artifacts(model, job, resolved_config, snapshot, output_directory, progress, *, recovered):
    task_id = _task_id_from_job(job)
    source = progress["source"]
    result = run_short_circuit_analysis(
        model,
        config=resolved_config,
        job=job,
    )
    result["task_id"] = task_id
    if result["channel_selection"]["mode"] in ("primary", "all_declared") and not progress.get("workspace"):
        for failure in snapshot.get("current_unit_resolution_failures", []):
            result["channel_selection"]["skipped"].append({**failure, "reason": "unverified_unit"})
    result["fault_connection_resolution"] = copy.deepcopy(snapshot.get("voltage_resolution"))
    result["provenance"] = {
        "model_parameters": "CloudPSS SDK Model.toJSON and Model.getAllComponents",
        "waveform": "CloudPSS SDK EMTResult.getPlotChannelData",
        "metrics": "short-circuit-analysis Skill runtime",
        "recovered_from_task": recovered,
    }
    if progress.get("workspace") is not None:
        result["workspace_submission"] = progress
    else:
        result["submission"] = progress

    task_dir = output_directory / _safe_path_part(task_id, "task")
    task_dir.mkdir(parents=True, exist_ok=True)
    analysis_path = task_dir / "analysis_result.json"
    model_parameters_path = task_dir / "model_parameters.json"
    task_path = task_dir / "task.json"
    waveform_path = task_dir / "waveform.csv"
    waveform_summary_path = task_dir / "waveform_summary.json"
    summary_csv_path = task_dir / "summary.csv"
    markdown_path = task_dir / "analysis_report.md"
    analysis_code_path = task_dir / "analysis_code.py"
    raw_waveform_dir_name = "raw_waveforms"
    waveform_metadata = _write_waveform_csv(
        waveform_path,
        _analysis_waveform_traces(job.result, result),
    )
    raw_waveform_metadata = _write_raw_channel_csvs(
        task_dir,
        raw_waveform_dir_name,
        _collect_all_waveform_traces(job.result),
        {
            row["channel"]: {
                "raw_unit": row.get("unit", {}).get("raw_unit"),
                "unit_source": row.get("unit", {}).get("unit_source"),
                "definition_rid": row.get("unit", {}).get("definition_rid"),
            }
            for row in result.get("channels", [])
            if row.get("kind") == "current"
        },
    )
    waveform_summary_metadata = _write_waveform_summary(waveform_summary_path, result)
    summary_csv_metadata = _write_summary_csv(summary_csv_path, result)
    markdown_metadata = _write_analysis_markdown(markdown_path, result)
    analysis_code_metadata = _write_analysis_code_snapshot(
        analysis_code_path,
        source=source,
        resolved_config=resolved_config,
        workspace_handoff=progress.get("workspace") or recovered,
    )
    result["waveform_files"] = {
        "selected": waveform_metadata,
        "raw": raw_waveform_metadata,
    }
    result["artifacts"] = {
        "waveform_summary": waveform_summary_metadata,
        "summary_csv": summary_csv_metadata,
        "analysis_report": markdown_metadata,
        "analysis_code": analysis_code_metadata,
    }
    if result["channel_selection"]["skipped"]:
        with markdown_path.open("a", encoding="utf-8") as report:
            report.write("\n## Skipped current sources\n")
            for skipped in result["channel_selection"]["skipped"]:
                report.write(f"- {skipped.get('component_id')} / {skipped.get('channel')}: {skipped['reason']}\n")
    _write_json(model_parameters_path, snapshot)
    _write_json(analysis_path, result)
    _write_json(
        task_path,
        {
            "task_id": task_id,
            "status": "complete",
            "model_rid": getattr(model, "rid", "") or source,
            "selection": progress.get("selection"),
            **({"workspace_submission": progress} if progress.get("workspace") else {}),
            "model_parameters": model_parameters_path.name,
            "analysis_result": analysis_path.name,
            "waveform": waveform_path.name,
            "waveform_summary": waveform_summary_path.name,
            "summary_csv": summary_csv_path.name,
            "analysis_report": markdown_path.name,
            "analysis_code": analysis_code_path.name,
            "raw_waveforms": raw_waveform_dir_name,
        },
    )
    return {"task_id": task_id}


def analyze_model_from_source(
    source: str,
    config: dict[str, Any] | None = None,
    *,
    output_dir: str | Path | None = None,
    timeout: int = 300,
    fetch_timeout: float = DEFAULT_MODEL_FETCH_TIMEOUT,
    workspace_handoff: str | Path | None = None,
    job_index: int | None = None,
    config_index: int | None = None,
) -> dict[str, Any]:
    """Run one analysis and return only its CloudPSS EMT task ID."""
    if not isinstance(source, str) or not source.strip():
        raise ValueError("A CloudPSS model RID or local model path is required")
    target_dir = Path(output_dir) if output_dir is not None else _default_output_dir()
    target_dir.mkdir(parents=True, exist_ok=True)

    stage = "model_loading"
    task_id: str | None = None
    simulation_completed = False
    try:
        prepared = None
        if workspace_handoff is not None:
            if job_index is not None or config_index is not None:
                raise ValueError("A handoff already specifies the EMT and parameter schemes")
            model, prepared = load_prepared_workspace(workspace_handoff)
            if Path(source).resolve() != Path(prepared["model_document"]).resolve():
                raise ValueError("Analysis source must be the document named in the handoff")
            binding = prepared["binding"]
            config = copy.deepcopy(config or {})
            analysis = config.setdefault("analysis", {})
            if analysis.get("target_fault_id", binding["component"]) != binding["component"]:
                raise ValueError("Requested fault differs from the prepared workspace")
            analysis["target_fault_id"] = binding["component"]
            if config.get("channels", {}).get("equivalent_pairs"):
                raise ValueError("The prepared workspace uses the recorded fault current")
        _configure_cloudpss_auth()
        if prepared is None:
            model = load_model_from_source(source, fetch_timeout=fetch_timeout)
        _emit_stage(stage)

        stage = "model_parameters"
        if prepared:
            job_index, config_index = binding["job_index"], binding["config_index"]
        selected = select_emt_schemes(model, job_index, config_index)
        model.context["currentConfig"] = selected["config_index"]
        model.context["currentJob"] = selected["job_index"]
        requested_analysis = config.get("analysis", {}) if isinstance(config, dict) else {}
        target_fault_id = (
            requested_analysis.get("target_fault_id")
            if isinstance(requested_analysis, dict)
            else None
        )
        snapshot = inspect_model(model, target_fault_id=target_fault_id)
        snapshot["selected_job_index"] = selected["job_index"]
        snapshot["selected_config_index"] = selected["config_index"]
        if prepared is not None:
            snapshot["declared_current_sources"] = [
                {**item, "signal_dimension": binding["dimension"]}
                for item in snapshot["declared_current_sources"]
                if item.get("component_id") == binding["component"]
                and item.get("channel") == binding["signal"]]
        if not snapshot.get("faults", {}).get("active"):
            raise RuntimeError(
                "No active fault scenario was found in the model. Configure a fault in CloudPSS "
                "before requesting short-circuit analysis."
            )

        window = _simulation_window(snapshot)
        target_window = _active_fault_window(snapshot, snapshot["target_fault"])
        if window is None or target_window is None or not (
            window[0] < target_window[0] < target_window[1] < window[1]
        ):
            raise ValueError("Selected EMT scheme must cover pre-fault, fault and post-fault windows")
        resolved_config = _merge_analysis_config(config, snapshot)
        for name in ("analysis_window", "prefault_window", "fault_window", "postfault_window", "steady_fault_window"):
            requested_window = resolved_config["analysis"].get(name)
            if requested_window is not None and not (
                isinstance(requested_window, (list, tuple)) and len(requested_window) == 2
                and all(type(value) in (float, int) and math.isfinite(value) for value in requested_window)
                and window[0] <= requested_window[0] < requested_window[1] <= window[1]
            ):
                raise ValueError(f"{name} must be inside the selected EMT time range {window}")
        _validate_window_order(resolved_config["analysis"], window)
        _validate_analysis_channel_prerequisites(snapshot, resolved_config)
        _emit_stage(stage)
        stage = "emt_analysis"
        receipt = target_dir / "submission.json"
        saved_context = {
            "schema": 1, "resolved_config": resolved_config, "snapshot": snapshot,
            "model_rid": getattr(model, "rid", "") or source, "model_name": getattr(model, "name", ""),
        }
        context_payload = json.dumps(saved_context, ensure_ascii=False, allow_nan=False).encode("utf-8")
        context_path = target_dir / "analysis-context.json"
        progress = {"status": "submission_started", "source": source, "selection": selected,
                    "analysis_context_sha256": hashlib.sha256(context_payload).hexdigest()}
        if prepared:
            progress["workspace"] = prepared
        with receipt.open("x", encoding="utf-8") as stream:
            json.dump(progress, stream, ensure_ascii=False)
        context_path.write_bytes(context_payload)

        def record_job(submitted):
            nonlocal task_id
            task_id = _task_id_from_job(submitted)
            progress.update(status="submitted", task_id=task_id,
                            revision_hash=(getattr(submitted, "args", {}) or {}).get("_ModelRevision"))
            # Keep the initial receipt readable if updating it is interrupted.
            pending = receipt.with_suffix(".tmp")
            _write_json(pending, progress)
            pending.replace(receipt)

        job = run_emt(model, timeout=timeout, on_submit=record_job, **selected)
        simulation_completed = True
        stage = "artifact_generation"
        task_id = _task_id_from_job(job)
        write_analysis_artifacts(model, job, resolved_config, snapshot, target_dir, progress)
        _emit_stage(stage)
        _emit_stage("complete")
        return {"task_id": task_id}
    except Exception as exc:
        task_id = task_id or getattr(exc, "emt_task_id", None)
        error = {
            "status": "failed",
            "source": source,
            "stage": stage,
            "error_type": type(exc).__name__,
            "error": str(exc),
        }
        if task_id is not None:
            error["task_id"] = task_id
            error_dir = target_dir / _safe_path_part(task_id, "task")
            error_dir.mkdir(parents=True, exist_ok=True)
            error_path = error_dir / "analysis_error.json"
            # Preserve result-name evidence without loading waveform samples into Agent context.
            if simulation_completed:
                try:
                    error["available_channels"] = [
                        {"plot_index": i, "channels": job.result.getPlotChannelNames(i)}
                        for i, _ in enumerate(job.result.getPlots())
                    ]
                except Exception as diagnostic_error:
                    error["channel_diagnostic_error"] = str(diagnostic_error)
        else:
            timestamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")[:-3]
            error_path = target_dir / f"analysis_error_{timestamp}.json"
        recovery = {}
        if task_id:
            recovery = _recovery_advice(task_id, target_dir, exc)
            if recovery["server_status"] != "COMPLETED":
                simulation_completed = False
            if recovery["server_status"] == "FAILED":
                error["local_error"] = error["error"]
                error["error"] = "CloudPSS EMT task FAILED"
            error.update(recovery)
            if error_path.exists():
                error_path = error_dir / f"analysis_error_{uuid4().hex}.json"
        _write_json(error_path, error)
        exc.public_error = {"stage": stage, "error_type": type(exc).__name__,
                            "message": error["error"], **recovery, "simulation_completed": simulation_completed,
                            "files_saved": False, "task_id": task_id,
                            "error_file": str(error_path)}
        raise


class MissingMeasurement(RuntimeError):
    """Waveforms exist, but the requested current was not recorded."""


def _recovery_advice(task_id, output_dir, exc):
    try:
        from .task_recovery import read_task
        state = read_task(task_id, action="status", timeout=10)["server_status"]
    except Exception:
        state = "UNKNOWN"
    action = "status"
    if state in {"FAILED", "CANCELLED", "CANCELED"}:
        action = "inspect_failure"
    elif state == "COMPLETED" and isinstance(exc, MissingMeasurement):
        action = "check_measurement"
    elif state in {"COMPLETED", "WAITING", "RUNNING", "QUEUED", "PENDING", "CREATED"}:
        action = "resume"
    advice = {"server_status": state, "next_action": action, "recoverable": action == "resume",
              "output_dir": str(output_dir)}
    if action in ("status", "resume"):
        args = ["python", "scripts/analyze.py", action, "--task-id", task_id]
        if action == "resume":
            args.extend(["--output-dir", str(output_dir)])
        advice["next_command"] = args
    return advice


def wait_for_completion(job, timeout: int = 300, interval: int = 3) -> int:
    start_time = time.time()
    while True:
        status = job.status()
        if status in {1, 2}:
            return status
        if time.time() - start_time > timeout:
            return -1
        time.sleep(interval)


def run_emt(model, *, timeout: int = 300, job_index=None, config_index=None, on_submit=None):
    if job_index is None and config_index is None:
        job = model.runEMT()
    else:
        job = model.runEMT(job=copy.deepcopy(model.jobs[job_index]),
                           config=copy.deepcopy(model.configs[config_index]))
    if on_submit is not None:
        on_submit(job)
    final_status = wait_for_completion(job, timeout=timeout)
    if final_status == -1:
        raise TimeoutError("EMT job timed out")
    if final_status == 2:
        raise RuntimeError("EMT job failed")
    if job.result is None:
        raise RuntimeError("EMT result has no waveform plots")
    logs = job.result.getMessagesByType("log") if hasattr(job.result, "getMessagesByType") else []
    errors = [m.get("data", {}).get("content", "") for m in logs
              if m.get("data", {}).get("level") in {"error", "fatal"}]
    if errors:
        exc = RuntimeError("EMT execution failed: " + "; ".join(errors)[:2000])
        exc.emt_task_id = _task_id_from_job(job)
        raise exc
    if not any(job.result.getPlotChannelNames(i) for i, _ in enumerate(job.result.getPlots())):
        raise RuntimeError("EMT result has no waveform plots")
    return job


def _plot_name(plot: dict[str, Any], index: int) -> str:
    return plot.get("key") or plot.get("name") or f"plot_{index}"


def _resolve_config(config: dict[str, Any] | None) -> dict[str, Any]:
    config = config or {}
    if config.get("output"):
        raise ValueError(
            "config.output is not supported; PromptToApp retrieves CloudPSS results by task_id"
        )
    analysis = config.get("analysis", {})
    thevenin = config.get("thevenin", analysis.get("thevenin", {}))
    channels = config.get("channels", {})
    if channels.get("current"):
        raise ValueError(
            "channels.current is not accepted as a substitute for model-declared "
            "fault or fault-bus current channels. Configure the CloudPSS model first."
        )
    if channels.get("voltage") or channels.get("generic"):
        raise ValueError(
            "channels.voltage and channels.generic cannot be analyzed as current; "
            "use channels.equivalent_pairs for power/voltage estimation."
        )
    steady_fault_window_explicit = bool(
        analysis.get("_steady_fault_window_explicit", "steady_fault_window" in analysis)
    )
    steady_fault_window = analysis.get("steady_fault_window")
    if steady_fault_window is None and analysis.get("fault_window") is not None:
        steady_fault_window = list(
            _steady_fault_window(
                analysis["fault_window"],
                float(analysis.get("steady_fault_trim_fraction", 0.2)),
            )
        )
    declared_current_sources = list(analysis.get("declared_current_sources", []))
    legacy_fault_channel = _source_text(analysis.get("fault_current_channel"))
    if not declared_current_sources and legacy_fault_channel:
        declared_current_sources = [
            {
                "kind": "fault_element",
                "component_id": analysis.get("target_fault_id"),
                "channel": legacy_fault_channel,
                "source": "analysis.fault_current_channel",
            }
        ]
    return {
        "base_voltage_kv": _optional_float(analysis.get("base_voltage_kv", analysis.get("base_voltage"))),
        "requested_base_voltage_kv": _optional_float(analysis.get("requested_base_voltage_kv")),
        "base_voltage_conflict": analysis.get("base_voltage_conflict"),
        "base_voltage_source": analysis.get("base_voltage_source"),
        "fault_bus": analysis.get("fault_bus"),
        "target_fault_id": analysis.get("target_fault_id"),
        "fault_type": analysis.get("fault_type"),
        "fault_type_code": analysis.get("fault_type_code"),
        "fault_phases": analysis.get("fault_phases", []),
        "fault_connection_type": analysis.get("fault_connection_type"),
        "terminal_connection": analysis.get("terminal_connection"),
        "declared_current_sources": declared_current_sources,
        "fault_current_channel": analysis.get("fault_current_channel"),
        "calibration_scale": float(analysis.get("calibration_scale", 1.0)),
        "power_scale_mw": float(analysis.get("power_scale_mw", 1.0)),
        "voltage_scale_pu": float(analysis.get("voltage_scale_pu", 1.0)),
        "nominal_voltage_pu": float(analysis.get("nominal_voltage_pu", 1.0)),
        "analysis_window": analysis.get("analysis_window"),
        "prefault_window": analysis.get("prefault_window"),
        "fault_window": analysis.get("fault_window"),
        "postfault_window": analysis.get("postfault_window"),
        "steady_fault_window": steady_fault_window,
        "steady_fault_window_explicit": steady_fault_window_explicit,
        "steady_fault_trim_fraction": float(analysis.get("steady_fault_trim_fraction", 0.2)),
        "min_samples": int(analysis.get("min_samples", 128)),
        "auto_max_channels": int(channels.get("auto_max_channels", 3)),
        "thevenin": {
            "enabled": bool(thevenin.get("enabled", analysis.get("enable_thevenin", True))),
            "system_base_mva": float(thevenin.get("system_base_mva", analysis.get("system_base_mva", 100.0))),
            "plant_rating_mva": _optional_float(
                thevenin.get("plant_rating_mva", thevenin.get("rating_mva", analysis.get("plant_rating_mva")))
            ),
            "reactive_compensation_mvar": _optional_float(
                thevenin.get("reactive_compensation_mvar", thevenin.get("shunt_compensation_mvar", 0.0))
            ),
            "xr_ratio": _optional_float(thevenin.get("xr_ratio", analysis.get("xr_ratio"))),
            "weak_scr_threshold": float(thevenin.get("weak_scr_threshold", 2.0)),
            "strong_scr_threshold": float(thevenin.get("strong_scr_threshold", 3.0)),
        },
        "channels": {
            "current": list(channels.get("current", [])),
            "voltage": list(channels.get("voltage", [])),
            "power": list(channels.get("power", [])),
            "reactive_power": list(channels.get("reactive_power", [])),
            "generic": list(channels.get("generic", [])),
        },
        "equivalent_pairs": list(channels.get("equivalent_pairs", [])),
    }


def _optional_float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    return float(value)


def _find_trace(result, channel_name: str) -> tuple[int, str, dict[str, list[float]]]:
    for plot_index, plot in enumerate(result.getPlots()):
        channel_names = list(result.getPlotChannelNames(plot_index))
        if channel_name not in channel_names:
            continue
        data = result.getPlotChannelData(plot_index, channel_name)
        if not data:
            continue
        x_values = [float(value) for value in data.get("x", [])]
        y_values = [float(value) for value in data.get("y", [])]
        if len(x_values) > 1 and len(x_values) == len(y_values):
            return plot_index, _plot_name(plot, plot_index), {"x": x_values, "y": y_values}
    raise KeyError(f"Trace not found: {channel_name}")


def _looks_like_current_channel(channel_name: str) -> bool:
    lower = channel_name.strip().lower()
    if not lower:
        return False
    stem = lower.split(":", 1)[0].strip()
    compact = re.sub(r"[^a-z0-9]+", "", stem)
    if not compact:
        return False
    excluded_tokens = ("power", "voltage", "vac", "vrms", "theta", "freq", "omega", "speed", "torque", "wr")
    if any(token in compact for token in excluded_tokens):
        return False
    if compact.startswith(("ifault", "iabc", "irms", "current")) or "current" in compact:
        return True
    if compact in {"i", "ia", "ib", "ic", "id", "iq", "it", "idc", "iac"}:
        return True
    return bool(re.search(r"(?:^|[^a-z0-9])i(?:a|b|c|abc|rms|t)?(?:$|[^a-z0-9])", stem))


def _looks_like_non_current_channel(channel_name: str) -> bool:
    """Reject explicit channels whose names identify voltage, power, or generic data."""
    compact = re.sub(r"[^a-z0-9]+", "", channel_name.strip().lower().split(":", 1)[0])
    if not compact:
        return False
    excluded_tokens = (
        "power",
        "voltage",
        "vac",
        "vrms",
        "generic",
        "theta",
        "freq",
        "omega",
        "speed",
        "torque",
        "wr",
    )
    if any(token in compact for token in excluded_tokens):
        return True
    return compact.startswith(("p", "q")) and not compact.startswith(("phase", "peak"))


def _channel_matches_fault(
    channel_name: str,
    *,
    fault_bus: str | None,
    preferred_channel: str | None,
    related_tokens: list[str],
) -> bool:
    """Check whether a current channel name identifies the active fault area."""
    channel_lower = str(channel_name).strip().lower()
    channel_stem = channel_lower.split(":", 1)[0]
    compact_channel = re.sub(r"[^a-z0-9]+", "", channel_stem)
    if preferred_channel:
        preferred = str(preferred_channel).strip().lower()
        if channel_lower == preferred or channel_lower.startswith(f"{preferred}:"):
            return True
    for token in related_tokens:
        preferred = str(token).strip().lower()
        if channel_lower == preferred or channel_lower.startswith(f"{preferred}:"):
            return True
    return False


def _auto_select_current_traces(
    result,
    max_channels: int,
    preferred_channel: str | None = None,
    fault_bus: str | None = None,
    related_tokens: list[str] | None = None,
) -> list[dict[str, Any]]:
    candidates: list[dict[str, Any]] = []
    for plot_index, plot in enumerate(result.getPlots()):
        for channel_name in result.getPlotChannelNames(plot_index):
            if not _looks_like_current_channel(channel_name):
                continue
            if not _channel_matches_fault(
                channel_name,
                fault_bus=fault_bus,
                preferred_channel=preferred_channel,
                related_tokens=related_tokens or [],
            ):
                continue
            data = result.getPlotChannelData(plot_index, channel_name)
            if not data:
                continue
            x_values = [float(value) for value in data.get("x", [])]
            y_values = [float(value) for value in data.get("y", [])]
            if len(x_values) > 1 and len(x_values) == len(y_values):
                candidates.append(
                    {
                        "kind": "current",
                        "channel": channel_name,
                        "plot_index": plot_index,
                        "plot": _plot_name(plot, plot_index),
                        "trace": {"x": x_values, "y": y_values},
                    }
                )
    if preferred_channel:
        preferred = preferred_channel.strip().lower()
        preferred_candidates = [
            item
            for item in candidates
            if item["channel"].strip().lower() == preferred
            or item["channel"].strip().lower().startswith(f"{preferred}:")
        ]
        if preferred_candidates:
            # Once the model declares the fault-current stem, do not mix in
            # another current channel when one phase is missing.
            candidates = preferred_candidates
    return candidates[:max_channels]


def _channel_selection(channels, sources):
    mode = channels.get("mode", "primary")
    if mode not in ("primary", "all_declared", "explicit"):
        raise ValueError("channels.mode must be primary, all_declared or explicit")
    if mode != "primary" and channels.get("equivalent_pairs"):
        raise ValueError("Direct current selection cannot be combined with equivalent_pairs")
    if mode != "explicit":
        if "targets" in channels:
            raise ValueError("channels.targets requires explicit mode")
        return mode, []
    targets = channels.get("targets")
    if not isinstance(targets, list) or not targets:
        raise ValueError("explicit mode requires channels.targets")
    for target in targets:
        if not isinstance(target, dict) or set(target) != {"component_id", "channel"}:
            raise ValueError("Each target requires component_id and channel")
        if not all(isinstance(v, str) and v.strip() for v in target.values()):
            raise ValueError("component_id and channel must be non-empty strings")
        if not any(all(source.get(k) == v for k, v in target.items()) for source in sources):
            raise ValueError(f"Undeclared or unverified current source: {target}")
    return mode, targets


def _select_declared_current_traces(
    result,
    max_channels: int,
    declared_sources: list[dict[str, Any]],
    *, mode="primary", targets=(), skipped=None,
) -> list[dict[str, Any]]:
    """Select traces only from model-declared fault or fault-bus channels."""
    if max_channels < 1:
        raise ValueError("channels.auto_max_channels must be positive")
    selected = []
    skipped = [] if skipped is None else skipped
    for source in declared_sources:
        identity = {key: source.get(key) for key in ("component_id", "channel")}
        if mode == "explicit" and identity not in targets:
            skipped.append({**identity, "reason": "not_requested"})
            continue
        if mode == "primary" and selected:
            skipped.append({**identity, "reason": "secondary_source"})
            continue
        channel_stem = _source_text(source.get("channel"))
        if not channel_stem:
            continue
        candidates: dict[int | None, dict[str, Any]] = {}
        expected = source.get("signal_dimension", source.get("current_unit", {}).get("signal_dimension"))
        for plot_index, plot in enumerate(result.getPlots()):
            for channel_name in result.getPlotChannelNames(plot_index):
                channel_text = str(channel_name)
                if not (
                    channel_text == channel_stem
                    or channel_text.startswith(f"{channel_stem}:")
                ):
                    continue
                suffix = channel_text[len(channel_stem):]
                if suffix and not re.fullmatch(r":(?:0|[1-9][0-9]*)", suffix):
                    raise ValueError(f"Invalid current component index in channel {channel_text!r}")
                index = int(suffix[1:]) if suffix else None
                if index in candidates:
                    raise ValueError(f"Duplicate EMT current channel {channel_text!r}")
                data = result.getPlotChannelData(plot_index, channel_text)
                if not data:
                    raise ValueError(f"Missing waveform data for EMT current channel {channel_text!r}")
                x_values = [float(value) for value in data.get("x", [])]
                y_values = [float(value) for value in data.get("y", [])]
                if len(x_values) < 2 or len(x_values) != len(y_values):
                    raise ValueError(f"Incomplete waveform data for EMT current channel {channel_text!r}")
                candidates[index] = {
                    "kind": "current",
                    "channel": channel_text,
                    "plot_index": plot_index,
                    "plot": _plot_name(plot, plot_index),
                    "trace": {"x": x_values, "y": y_values},
                    "declared_source": dict(source),
                }
        if not candidates:
            skipped.append({**identity, "reason": "missing_waveform"})
            continue
        if any(item["declared_source"]["channel"] == channel_stem for item in selected):
            raise ValueError(f"Ambiguous declared source for {channel_stem}")
        if None in candidates:
            if len(candidates) != 1 or expected not in (None, 1):
                raise ValueError(f"Inconsistent scalar and component output for {channel_stem!r}; expected dimension {expected}")
            selected.append(candidates[None])
            continue
        indices = sorted(candidates)
        expected_count = expected if expected is not None else len(indices)
        if len(indices) != expected_count or any(index != offset for offset, index in enumerate(indices)):
            raise ValueError(
                f"Incomplete or unexpected EMT current components for {channel_stem!r}: "
                f"received indices {indices}, expected {expected_count} contiguous indices from 0"
            )
        chosen = indices[:max_channels] if mode == "primary" else indices
        if len(chosen) < len(indices):
            skipped.append({**identity, "reason": "channel_cap", "indices": indices[max_channels:]})
        selected.extend(candidates[index] for index in chosen)
    return selected


def _validate_fault_related_channels(
    selected: list[dict[str, Any]],
    *,
    fault_bus: str | None,
    preferred_channel: str | None,
    related_tokens: list[str],
) -> None:
    unrelated = [
        str(item["channel"])
        for item in selected
        if not _channel_matches_fault(
            str(item["channel"]),
            fault_bus=fault_bus,
            preferred_channel=preferred_channel,
            related_tokens=related_tokens,
        )
    ]
    if unrelated:
        raise ValueError(
            "Configured current channels are not associated with the active fault "
            f"or fault bus {fault_bus!r}: {', '.join(unrelated)}. "
            "Configure and output the fault-element or fault-bus current channels."
        )


def _select_explicit_traces(result, channel_config: dict[str, list[str]]) -> list[dict[str, Any]]:
    selected: list[dict[str, Any]] = []
    for kind, names in channel_config.items():
        if kind not in {"current"}:
            continue
        for channel_name in names:
            if _looks_like_non_current_channel(str(channel_name)):
                raise ValueError(
                    f"Configured current channel is not a recognized current trace: {channel_name}. "
                    "Use channels.equivalent_pairs for power/voltage traces."
                )
            plot_index, plot, trace = _find_trace(result, channel_name)
            selected.append(
                {
                    "kind": "current",
                    "channel": channel_name,
                    "plot_index": plot_index,
                    "plot": plot,
                    "trace": trace,
                }
            )
    return selected


def _channel_match_keys(channel_name: str, kind: str) -> set[str]:
    """Return stable naming keys used to pair power and voltage channels."""
    lower = channel_name.strip().lower()
    stem, _, suffix = lower.partition(":")
    keys: set[str] = set()
    if kind == "power":
        match = re.search(r"(?:^|[^a-z0-9])(?:#?p|power)[_ -]?(\d+)", stem)
        if match:
            keys.add(f"ordinal:{int(match.group(1)) - 1}")
    else:
        match = re.search(r"(?:^|[^a-z0-9])(?:v|vac|voltage|vrms)[_ -]?(\d+)", stem)
        if match:
            keys.add(f"ordinal:{int(match.group(1)) - 1}")
        elif suffix.isdigit() and stem in {"v", "vac", "voltage", "vrms"}:
            keys.add(f"ordinal:{int(suffix)}")
    for token in re.findall(r"(?:bus|母线|phase|相)[a-z0-9]+", stem):
        keys.add(f"label:{token}")
    for token in re.findall(r"(?:^|[^a-z])(a|b|c)(?:$|[^a-z])", stem):
        keys.add(f"phase:{token}")
    return keys


def _pair_named_channels(
    power_names: list[str],
    voltage_names: list[str],
    max_channels: int,
) -> list[dict[str, str]]:
    """Pair channels only when names provide a non-ambiguous relationship."""
    pairs: list[dict[str, str]] = []
    unused_voltage = set(voltage_names)
    for power_name in power_names:
        candidates = [
            voltage_name
            for voltage_name in unused_voltage
            if _channel_match_keys(power_name, "power")
            & _channel_match_keys(voltage_name, "voltage")
        ]
        if len(candidates) != 1:
            continue
        voltage_name = candidates[0]
        pairs.append({"power": power_name, "voltage": voltage_name})
        unused_voltage.remove(voltage_name)
        if len(pairs) >= max_channels:
            break
    return pairs


def _window_values(
    x_values: list[float],
    y_values: list[float],
    window: list[float] | tuple[float, float] | None,
    *,
    default_start: float,
    default_end: float,
    exclude_end: bool = False,
) -> tuple[list[float], list[float]]:
    if window:
        if len(window) != 2:
            raise ValueError("time window must be [start, end]")
        start = float(window[0])
        end = float(window[1])
    else:
        start = default_start
        end = default_end
    if not math.isfinite(start) or not math.isfinite(end) or end <= start:
        raise ValueError("time window must have finite start < end")
    tolerance = max(1e-9, abs(x_values[-1] - x_values[0]) * 1e-9)
    if start < x_values[0] and x_values[0] - start <= tolerance:
        start = x_values[0]
    if end > x_values[-1] and end - x_values[-1] <= tolerance:
        end = x_values[-1]
    if start < x_values[0] or end > x_values[-1]:
        raise ValueError(
            f"time window [{start:g}, {end:g}] is outside waveform range "
            f"[{x_values[0]:g}, {x_values[-1]:g}]"
        )
    out_x: list[float] = []
    out_y: list[float] = []
    for x_value, y_value in zip(x_values, y_values):
        if start <= x_value <= end and not (exclude_end and x_value == end):
            out_x.append(x_value)
            out_y.append(y_value)
    return out_x, out_y


def _rms(values: list[float]) -> float:
    if not values:
        raise ValueError("Cannot calculate RMS for empty values")
    return math.sqrt(sum(value * value for value in values) / len(values))


def _mean_abs(values: list[float]) -> float:
    if not values:
        raise ValueError("Cannot calculate mean for empty values")
    return sum(abs(value) for value in values) / len(values)


def _mean(values: list[float]) -> float:
    if not values:
        raise ValueError("Cannot calculate mean for empty values")
    return sum(values) / len(values)


def _peak(values: list[float]) -> float:
    if not values:
        raise ValueError("Cannot calculate peak for empty values")
    return max(abs(value) for value in values)


def _validate_time_axis(x_values: list[float]) -> None:
    if any(not math.isfinite(value) for value in x_values):
        raise ValueError("Waveform time axis contains non-finite values")
    if any(x_values[index] >= x_values[index + 1] for index in range(len(x_values) - 1)):
        raise ValueError("Waveform time axis is not strictly increasing")


def _default_windows(x_values: list[float]) -> dict[str, tuple[float, float]]:
    start = x_values[0]
    end = x_values[-1]
    duration = end - start
    if duration <= 0:
        raise ValueError("Invalid time axis duration")
    early_end = start + min(0.5, duration * 0.2)
    mid_start = start + duration * 0.2
    mid_end = start + duration * 0.8
    late_start = end - min(0.5, duration * 0.2)
    return {
        "prefault": (start, early_end),
        "fault": (mid_start, mid_end),
        "postfault": (late_start, end),
    }


def _short_circuit_mva(current_rms: float, base_voltage_kv: float) -> float:
    return math.sqrt(3.0) * base_voltage_kv * abs(current_rms)


def _grid_strength(scr: float | None, weak_threshold: float, strong_threshold: float) -> str:
    if scr is None:
        return "not_assessed"
    if scr < weak_threshold:
        return "weak"
    if scr < strong_threshold:
        return "medium"
    return "strong"


def _grid_strength_note(strength: str) -> str:
    notes = {
        "strong": "Short-circuit strength is above the configured strong-grid threshold.",
        "medium": "Short-circuit strength is in the intermediate range; voltage/reactive support and controls should be reviewed.",
        "weak": "Short-circuit strength is below the configured weak-grid threshold; detailed IBR/control interaction studies are recommended.",
        "not_assessed": "Plant rating was not provided, so SCR/ESCR was not assessed.",
    }
    return notes.get(strength, "Unknown grid-strength classification.")


def _thevenin_from_short_circuit(
    *,
    short_circuit_mva: float,
    base_voltage_kv: float,
    system_base_mva: float,
    plant_rating_mva: float | None,
    reactive_compensation_mvar: float | None,
    xr_ratio: float | None,
    weak_scr_threshold: float,
    strong_scr_threshold: float,
) -> dict[str, Any]:
    if short_circuit_mva <= 0:
        raise ValueError("short_circuit_mva must be positive to compute Thevenin equivalent")
    if base_voltage_kv <= 0:
        raise ValueError("base_voltage_kv must be positive to compute Thevenin equivalent")
    if system_base_mva <= 0:
        raise ValueError("system_base_mva must be positive to compute Thevenin equivalent")

    z_base_ohm = base_voltage_kv * base_voltage_kv / system_base_mva
    z_th_ohm_mag = base_voltage_kv * base_voltage_kv / short_circuit_mva
    z_th_pu_mag = system_base_mva / short_circuit_mva
    z_ohm: dict[str, Any] = {
        "magnitude": z_th_ohm_mag,
        "real": None,
        "imag": None,
        "xr_ratio": xr_ratio,
    }
    z_pu: dict[str, Any] = {
        "magnitude": z_th_pu_mag,
        "real": None,
        "imag": None,
        "xr_ratio": xr_ratio,
    }
    if xr_ratio is not None and xr_ratio > 0:
        r_ohm = z_th_ohm_mag / math.sqrt(1.0 + xr_ratio * xr_ratio)
        x_ohm = r_ohm * xr_ratio
        r_pu = z_th_pu_mag / math.sqrt(1.0 + xr_ratio * xr_ratio)
        x_pu = r_pu * xr_ratio
        z_ohm.update({"real": r_ohm, "imag": x_ohm})
        z_pu.update({"real": r_pu, "imag": x_pu})

    scr = None
    escr = None
    q_comp = reactive_compensation_mvar if reactive_compensation_mvar is not None else 0.0
    if plant_rating_mva is not None and plant_rating_mva > 0:
        scr = short_circuit_mva / plant_rating_mva
        escr = (short_circuit_mva - q_comp) / plant_rating_mva

    strength_basis = escr if escr is not None else scr
    strength = _grid_strength(strength_basis, weak_scr_threshold, strong_scr_threshold)
    return {
        "method": "derived_from_short_circuit_capacity",
        "formula": "Zth=Vll^2/Ssc; SCR=Ssc/Srated; ESCR=(Ssc-Qcomp)/Srated",
        "base_voltage_kv": base_voltage_kv,
        "system_base_mva": system_base_mva,
        "z_base_ohm": z_base_ohm,
        "z_th_ohm": z_ohm,
        "z_th_pu": z_pu,
        "short_circuit_capacity_mva": short_circuit_mva,
        "plant_rating_mva": plant_rating_mva,
        "reactive_compensation_mvar": q_comp,
        "scr": scr,
        "escr": escr,
        "weak_scr_threshold": weak_scr_threshold,
        "strong_scr_threshold": strong_scr_threshold,
        "grid_strength": strength,
        "assessment": _grid_strength_note(strength),
    }


def _steady_fault_window(
    fault_window: list[float] | tuple[float, float] | None,
    trim_fraction: float,
) -> tuple[float, float] | None:
    if not fault_window:
        return None
    if len(fault_window) != 2:
        raise ValueError("fault_window must be [start, end]")
    start = float(fault_window[0])
    end = float(fault_window[1])
    if not math.isfinite(start) or not math.isfinite(end) or end <= start:
        raise ValueError("fault_window must have finite start < end")
    if not 0 <= trim_fraction < 0.5:
        raise ValueError("steady_fault_trim_fraction must be in [0, 0.5)")
    # Match decimal CLI bounds even when a sample lies exactly on a trimmed edge.
    left, right = Decimal(str(start)), Decimal(str(end))
    trim = (right - left) * Decimal(str(trim_fraction))
    return float(left + trim), float(right - trim)


def analyze_short_circuit_trace(
    trace: dict[str, list[float]],
    *,
    kind: str,
    base_voltage_kv: float | None,
    current_scale: float,
    analysis_window: list[float] | tuple[float, float] | None,
    prefault_window: list[float] | tuple[float, float] | None,
    fault_window: list[float] | tuple[float, float] | None,
    postfault_window: list[float] | tuple[float, float] | None,
    steady_fault_window: list[float] | tuple[float, float] | None = None,
    steady_fault_trim_fraction: float = 0.2,
    min_samples: int = 128,
) -> dict[str, Any]:
    x_raw = trace["x"]
    y_raw = [value * current_scale if kind == "current" else value for value in trace["y"]]
    _validate_time_axis(x_raw)
    if len(x_raw) < 2 or len(x_raw) != len(y_raw) or not all(map(math.isfinite, y_raw)):
        raise ValueError("Expected matching, finite waveform samples")

    total_start = x_raw[0]
    total_end = x_raw[-1]
    win_x, win_y = _window_values(x_raw, y_raw, analysis_window, default_start=total_start, default_end=total_end)
    if len(win_x) < max(2, min_samples):
        raise ValueError(f"Not enough samples in analysis window: {len(win_x)} < {min_samples}")

    defaults = _default_windows(win_x)
    pre = prefault_window or defaults["prefault"]
    fault = fault_window or defaults["fault"]
    post = postfault_window or defaults["postfault"]

    def samples(bounds, name, exclude_end=False):
        times, values = _window_values(
            win_x, win_y, bounds, default_start=bounds[0], default_end=bounds[1],
            exclude_end=exclude_end,
        )
        if not times:
            raise ValueError(f"{name} {bounds} contains no samples; first sample interval "
                             f"is {win_x[1] - win_x[0]:g} s")
        return times, values

    pre_x, prefault_values = samples(pre, "prefault_window", pre[1] == fault[0])
    fault_x, fault_values = samples(fault, "fault_window", fault[1] == post[0])
    post_x, postfault_values = samples(post, "postfault_window")
    if len(fault_x) < 2:
        raise ValueError(f"fault_window {fault} requires at least two samples")
    # Trim the declared event interval, not the first/last samples inside it.
    selected_fault_window = list(fault)
    steady_window = _steady_fault_window(
        steady_fault_window or selected_fault_window,
        0.0 if steady_fault_window else steady_fault_trim_fraction,
    )
    if steady_window[0] < fault[0] or steady_window[1] > fault[1]:
        raise ValueError("steady_fault_window must be inside fault_window")
    steady_x, steady_values = _window_values(
        win_x,
        win_y,
        list(steady_window) if steady_window else None,
        default_start=selected_fault_window[0],
        default_end=selected_fault_window[1],
        exclude_end=steady_window[1] == fault[1] == post[0],
    )
    steady_valid = len(steady_values) >= 2

    peak_current = _peak(win_y)
    fault_peak = _peak(fault_values)
    prefault_rms = _rms(prefault_values)
    fault_rms = _rms(fault_values)
    postfault_rms = _rms(postfault_values)
    steady_fault_peak = _peak(steady_values) if steady_valid else None
    steady_fault_rms = _rms(steady_values) if steady_valid else None
    # The window mean can include residual AC. It is not an identified DC component.
    dc_offset = _mean(fault_values)
    thermal = {}
    if kind == "current":
        # Integrate i² over measured intervals only, with no extrapolation to switching edges.
        duration = fault_x[-1] - fault_x[0]
        integral = math.fsum(
            (fault_x[i] - fault_x[i - 1]) * (fault_values[i - 1] ** 2 + fault_values[i] ** 2) / 2
            for i in range(1, len(fault_x))
        )
        thermal = {
            "sample_duration_s": duration,
            "sample_i2t_ka2_s": integral,
            "sample_thermal_equivalent_ka": math.sqrt(integral / duration),
        }
    min_current = min(win_y)
    max_current = max(win_y)
    max_index = max(range(len(win_y)), key=lambda index: abs(win_y[index]))

    return {
        "method": "direct_current_channel" if kind == "current" else "generic_waveform",
        "sample_count": len(win_x),
        "t_start": win_x[0],
        "t_end": win_x[-1],
        "prefault_window_start": pre_x[0],
        "prefault_window_end": pre_x[-1],
        "postfault_window_start": post_x[0],
        "postfault_window_end": post_x[-1],
        "steady_fault_requested_window_s": list(steady_window),
        "fault_window_start": fault_x[0],
        "fault_window_end": fault_x[-1],
        "steady_fault_window_start": steady_x[0] if steady_x else None,
        "steady_fault_window_end": steady_x[-1] if steady_x else None,
        "steady_fault_window_issue": None if steady_valid else "insufficient_samples",
        "fault_window_sample_count": len(fault_x),
        "prefault_window_sample_count": len(prefault_values),
        "postfault_window_sample_count": len(postfault_values),
        "boundary_policy": "shared_endpoints_belong_to_later_window",
        "steady_fault_window_sample_count": len(steady_x),
        "steady_fault_window_policy": (
            "explicit" if steady_fault_window else f"trim_{steady_fault_trim_fraction:g}_each_side"
        ),
        "min_current": min_current,
        "max_current": max_current,
        "peak_current": peak_current,
        "peak_current_time_s": win_x[max_index],
        "fault_peak_current": fault_peak,
        "steady_fault_peak_current": steady_fault_peak,
        "prefault_rms_current": prefault_rms,
        "fault_rms_current": fault_rms,
        "steady_fault_rms_current": steady_fault_rms,
        "steady_to_fault_rms_ratio": steady_fault_rms / fault_rms if steady_valid and fault_rms > 1e-12 else None,
        "postfault_rms_current": postfault_rms,
        "fault_to_prefault_rms_ratio": fault_rms / prefault_rms if prefault_rms > 1e-12 else None,
        "postfault_to_prefault_rms_ratio": postfault_rms / prefault_rms if prefault_rms > 1e-12 else None,
        "dc_offset_estimate": dc_offset,
        "fault_crest_factor": fault_peak / fault_rms if fault_rms > 0 else None,
        **thermal,
        "short_circuit_mva": _short_circuit_mva(fault_rms, base_voltage_kv) if base_voltage_kv is not None else None,
        "steady_fault_short_circuit_mva": (
            _short_circuit_mva(steady_fault_rms, base_voltage_kv) if steady_valid and base_voltage_kv is not None else None
        ),
    }


def _equivalent_current_trace(
    power_trace: dict[str, list[float]],
    voltage_trace: dict[str, list[float]],
    *,
    power_scale_mw: float,
    voltage_scale_pu: float,
    base_voltage_kv: float,
    nominal_voltage_pu: float,
) -> dict[str, list[float]]:
    p_x = power_trace["x"]
    p_y = power_trace["y"]
    v_x = voltage_trace["x"]
    v_y = voltage_trace["y"]
    if len(p_x) != len(v_x) or any(abs(a - b) > 1e-9 for a, b in zip(p_x, v_x)):
        raise ValueError("Power and voltage traces must share the same time axis")

    currents: list[float] = []
    for p_value, v_value in zip(p_y, v_y):
        voltage_pu = abs(v_value * voltage_scale_pu)
        if voltage_pu < 1e-6:
            voltage_pu = nominal_voltage_pu
        # S(MVA) = sqrt(3) * V(kV) * I(kA), so I(kA) = P(MW) / (sqrt(3) * V(kV)).
        current_ka = abs(p_value * power_scale_mw) / (math.sqrt(3.0) * base_voltage_kv * voltage_pu)
        currents.append(current_ka)
    return {"x": list(p_x), "y": currents}


def _select_equivalent_pairs(result, pairs: list[Any]) -> list[dict[str, Any]]:
    selected: list[dict[str, Any]] = []
    for pair in pairs:
        if not isinstance(pair, dict):
            raise ValueError("equivalent_pairs entries must be objects")
        power_channel = pair.get("power")
        voltage_channel = pair.get("voltage")
        if not power_channel or not voltage_channel:
            raise ValueError("equivalent_pairs requires power and voltage fields")
        p_plot_index, p_plot, p_trace = _find_trace(result, str(power_channel))
        _, _, v_trace = _find_trace(result, str(voltage_channel))
        selected.append(
            {
                "kind": "equivalent_current",
                "channel": f"{power_channel}|{voltage_channel}",
                "plot_index": p_plot_index,
                "plot": p_plot,
                "trace": p_trace,
                "voltage_trace": v_trace,
                "power_channel": str(power_channel),
                "voltage_channel": str(voltage_channel),
            }
        )
    return selected


def _auto_equivalent_pairs(result, max_channels: int) -> list[dict[str, Any]]:
    power_names: list[str] = []
    voltage_names: list[str] = []
    for plot_index, _plot in enumerate(result.getPlots()):
        for channel_name in result.getPlotChannelNames(plot_index):
            lower = channel_name.lower()
            if lower.startswith("#p"):
                power_names.append(channel_name)
            elif lower.startswith("v") or "vac" in lower or "vrms" in lower:
                voltage_names.append(channel_name)
    pairs = _pair_named_channels(power_names, voltage_names, max_channels)
    return _select_equivalent_pairs(result, pairs)


def _summarize_thevenin(rows: list[dict[str, Any]]) -> dict[str, Any]:
    thevenin_rows = [row["analysis"]["thevenin"] for row in rows if row["analysis"].get("thevenin")]
    if not thevenin_rows:
        return {
            "enabled": False,
            "channel_count": 0,
        }
    scr_values = [row["scr"] for row in thevenin_rows if row.get("scr") is not None]
    escr_values = [row["escr"] for row in thevenin_rows if row.get("escr") is not None]
    strength_rank = {"weak": 0, "medium": 1, "strong": 2, "not_assessed": 3}
    worst = min((row["grid_strength"] for row in thevenin_rows), key=lambda item: strength_rank.get(item, 99))
    return {
        "enabled": True,
        "channel_count": len(thevenin_rows),
        "min_z_th_pu_magnitude": min(row["z_th_pu"]["magnitude"] for row in thevenin_rows),
        "max_z_th_pu_magnitude": max(row["z_th_pu"]["magnitude"] for row in thevenin_rows),
        "min_z_th_ohm_magnitude": min(row["z_th_ohm"]["magnitude"] for row in thevenin_rows),
        "max_z_th_ohm_magnitude": max(row["z_th_ohm"]["magnitude"] for row in thevenin_rows),
        "min_scr": min(scr_values) if scr_values else None,
        "min_escr": min(escr_values) if escr_values else None,
        "worst_grid_strength": worst,
    }


def _check_equivalent_fault(fault_type, pairs):
    if pairs and fault_type not in (None, "three_phase_fault"):
        raise ValueError("This power/voltage estimate requires a three-phase fault; use direct current waveforms")


def run_short_circuit_analysis(
    model,
    config: dict[str, Any] | None = None,
    *,
    job=None,
    timeout: int = 300,
) -> dict[str, Any]:
    """Analyze one existing or newly created EMT Job without exporting report files."""
    resolved = _resolve_config(config)
    balanced_metrics = resolved["fault_type"] in (None, "three_phase_fault")
    _check_equivalent_fault(resolved["fault_type"], resolved["equivalent_pairs"])
    if balanced_metrics and (resolved["base_voltage_kv"] is None or resolved["base_voltage_kv"] <= 0):
        raise ValueError(
            "analysis.base_voltage_kv is required and must be positive; "
            "resolve it from the active fault bus or provide it explicitly."
        )
    if job is None:
        job = run_emt(model, timeout=timeout)
    task_id = _task_id_from_job(job)

    equivalent_selected = _select_equivalent_pairs(job.result, resolved["equivalent_pairs"]) if resolved["equivalent_pairs"] else []
    selected: list[dict[str, Any]] = []
    channels = (config or {}).get("channels", {})
    mode, targets = _channel_selection(channels, resolved["declared_current_sources"])
    skipped = []
    if not equivalent_selected:
        declared_sources = list(resolved.get("declared_current_sources", []))
        if not declared_sources:
            raise RuntimeError(
                "The active fault element or fault bus declares no usable current channel. "
                f"Fault bus {resolved['fault_bus']!r}: configure a declared current channel "
                "with verifiable unit metadata before retrying the analysis."
            )
        selected = _select_declared_current_traces(
            job.result,
            resolved["auto_max_channels"],
            declared_sources, mode=mode, targets=targets, skipped=skipped,
        )
    if selected:
        declared_stems = [
            str(source.get("channel"))
            for source in resolved.get("declared_current_sources", [])
            if source.get("channel")
        ]
        _validate_fault_related_channels(
            selected,
            fault_bus=resolved["fault_bus"],
            preferred_channel=None,
            related_tokens=declared_stems,
        )
    if not selected and not equivalent_selected:
        raise MissingMeasurement(
            "No EMT current channel declared by the active fault element or fault bus was found. "
            f"Fault bus {resolved['fault_bus']!r}: configure the declared channel in the EMT "
            "output before retrying the analysis."
        )

    rows: list[dict[str, Any]] = []
    for item in selected:
        declared_source = item.get("declared_source", {})
        unit_metadata = declared_source.get("current_unit", {})
        unit_scale_to_ka = float(unit_metadata.get("unit_scale_to_ka"))
        calibration_scale = resolved["calibration_scale"]
        effective_current_scale = unit_scale_to_ka * calibration_scale
        analysis = analyze_short_circuit_trace(
            item["trace"],
            kind=item["kind"],
            base_voltage_kv=resolved["base_voltage_kv"] if balanced_metrics else None,
            current_scale=effective_current_scale,
            analysis_window=resolved["analysis_window"],
            prefault_window=resolved["prefault_window"],
            fault_window=resolved["fault_window"],
            postfault_window=resolved["postfault_window"],
            steady_fault_window=(
                resolved["steady_fault_window"]
                if resolved["steady_fault_window_explicit"]
                else None
            ),
            steady_fault_trim_fraction=resolved["steady_fault_trim_fraction"],
            min_samples=resolved["min_samples"],
        )
        rows.append(
            {
                "kind": item["kind"],
                "plot_index": item["plot_index"],
                "plot": item["plot"],
                "channel": item["channel"],
                "source": declared_source,
                "unit": {
                    **unit_metadata,
                    "calibration_scale": calibration_scale,
                    "effective_current_scale": effective_current_scale,
                },
                "analysis": analysis,
            }
        )

    for item in equivalent_selected:
        eq_trace = _equivalent_current_trace(
            item["trace"],
            item["voltage_trace"],
            power_scale_mw=resolved["power_scale_mw"],
            voltage_scale_pu=resolved["voltage_scale_pu"],
            base_voltage_kv=resolved["base_voltage_kv"],
            nominal_voltage_pu=resolved["nominal_voltage_pu"],
        )
        analysis = analyze_short_circuit_trace(
            eq_trace,
            kind="current",
            base_voltage_kv=resolved["base_voltage_kv"],
            current_scale=1.0,
            analysis_window=resolved["analysis_window"],
            prefault_window=resolved["prefault_window"],
            fault_window=resolved["fault_window"],
            postfault_window=resolved["postfault_window"],
            steady_fault_window=(
                resolved["steady_fault_window"]
                if resolved["steady_fault_window_explicit"]
                else None
            ),
            steady_fault_trim_fraction=resolved["steady_fault_trim_fraction"],
            min_samples=resolved["min_samples"],
        )
        analysis["method"] = "estimated_from_power_voltage"
        rows.append(
            {
                "kind": "equivalent_current",
                "plot_index": item["plot_index"],
                "plot": item["plot"],
                "channel": item["channel"],
                "unit": {
                    "raw_unit": "kA",
                    "normalized_unit": "kA",
                    "unit_source": "derived_from_power_voltage_formula",
                    "unit_scale_to_ka": 1.0,
                    "calibration_scale": 1.0,
                    "effective_current_scale": 1.0,
                },
                "source_channels": {
                    "power": item["power_channel"],
                    "voltage": item["voltage_channel"],
                },
                "analysis": analysis,
            }
        )
    if not rows:
        raise RuntimeError(
            "No usable analysis channels were found. Configure a current channel on the active "
            "fault element or fault bus, or explicitly provide equivalent_pairs for estimation."
        )

    thevenin_enabled = balanced_metrics and resolved["thevenin"]["enabled"]
    if thevenin_enabled:
        for row in rows:
            row["analysis"]["thevenin"] = _thevenin_from_short_circuit(
                short_circuit_mva=row["analysis"]["short_circuit_mva"],
                base_voltage_kv=resolved["base_voltage_kv"],
                system_base_mva=resolved["thevenin"]["system_base_mva"],
                plant_rating_mva=resolved["thevenin"]["plant_rating_mva"],
                reactive_compensation_mvar=resolved["thevenin"]["reactive_compensation_mvar"],
                xr_ratio=resolved["thevenin"]["xr_ratio"],
                weak_scr_threshold=resolved["thevenin"]["weak_scr_threshold"],
                strong_scr_threshold=resolved["thevenin"]["strong_scr_threshold"],
            )

    max_peak = max(row["analysis"]["peak_current"] for row in rows)
    max_fault_rms = max(row["analysis"]["fault_rms_current"] for row in rows)
    steady = [row["analysis"] for row in rows if row["analysis"]["steady_fault_rms_current"] is not None]
    max_steady_fault_rms = max((m["steady_fault_rms_current"] for m in steady), default=None)
    max_steady_scc = max((m["steady_fault_short_circuit_mva"] for m in steady), default=None) if balanced_metrics else None
    max_scc = max(row["analysis"]["short_circuit_mva"] for row in rows) if balanced_metrics else None
    thevenin_summary = _summarize_thevenin(rows)
    result_data = {
        "channel_selection": {
            "mode": "equivalent" if equivalent_selected else mode,
            "selected": [{"component_id": item["declared_source"].get("component_id"),
                          "channel": item["channel"]} for item in selected],
            "skipped": skipped,
        },
        "model": getattr(model, "name", ""),
        "model_rid": getattr(model, "rid", ""),
        "task_id": task_id,
        "analysis": {
            "base_voltage_kv": resolved["base_voltage_kv"],
            "base_voltage_source": resolved["base_voltage_source"],
            "requested_base_voltage_kv": resolved["requested_base_voltage_kv"],
            "base_voltage_conflict": resolved["base_voltage_conflict"],
            "fault_bus": resolved["fault_bus"],
            "target_fault_id": resolved["target_fault_id"],
            "fault_type": resolved["fault_type"],
            "fault_type_code": resolved["fault_type_code"],
            "fault_phases": resolved["fault_phases"],
            "fault_connection_type": resolved["fault_connection_type"],
            "terminal_connection": resolved["terminal_connection"],
            "normalized_current_unit": "kA",
            "calibration_scale": resolved["calibration_scale"],
            "power_scale_mw": resolved["power_scale_mw"],
            "voltage_scale_pu": resolved["voltage_scale_pu"],
            "nominal_voltage_pu": resolved["nominal_voltage_pu"],
            "analysis_window": resolved["analysis_window"],
            "prefault_window": resolved["prefault_window"],
            "fault_window": resolved["fault_window"],
            "postfault_window": resolved["postfault_window"],
            "steady_fault_window": resolved["steady_fault_window"],
            "steady_fault_window_explicit": resolved["steady_fault_window_explicit"],
            "steady_fault_trim_fraction": resolved["steady_fault_trim_fraction"],
            "min_samples": resolved["min_samples"],
        },
        "thevenin": {
            "enabled": thevenin_enabled,
            "input": resolved["thevenin"],
            "summary": thevenin_summary,
        },
        "summary": {
            "channel_count": len(rows),
            "max_peak_current": max_peak,
            "max_fault_peak_current": max(row["analysis"]["fault_peak_current"] for row in rows),
            "max_fault_rms_current": max_fault_rms,
            "max_steady_fault_rms_current": max_steady_fault_rms,
            "max_short_circuit_mva": max_scc,
            "max_steady_fault_short_circuit_mva": max_steady_scc,
            "min_scr": thevenin_summary.get("min_scr"),
            "min_escr": thevenin_summary.get("min_escr"),
            "worst_grid_strength": thevenin_summary.get("worst_grid_strength"),
            "methods": sorted({row["analysis"]["method"] for row in rows}),
        },
        "channels": rows,
        "provenance": {
            "waveform": "CloudPSS EMTResult.getPlotChannelData",
            "metrics": "short-circuit-analysis Skill runtime",
        },
    }

    return result_data
