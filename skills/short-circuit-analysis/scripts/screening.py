"""Screen existing short-circuit current metrics against explicit limits."""

import csv
import json
import math
import sys


METRICS = {
    "fault_rms_current": "fault_window",
    "fault_peak_current": "fault_window",
    "steady_fault_rms_current": "steady_fault_window",
    "steady_fault_peak_current": "steady_fault_window",
    "prefault_rms_current": "prefault_window",
    "postfault_rms_current": "postfault_window",
}
RESULT_SELECTORS = {"model_rid", "task_id", "fault_id", "fault_bus"}
SELECTORS = RESULT_SELECTORS | {"component_id", "channel", "plot_index"}
RULE_FIELDS = SELECTORS | {
    "id", "metric", "unit", "limit_source", "min", "max", "min_inclusive",
    "max_inclusive", "window", "all_channels",
}
STATUS = ("within_limits", "above_limit", "below_limit", "undetermined")
COMPLETE_STATES = ("complete", "completed", "succeeded", "success")
FIELDS = (
    "result_file", "task_id", "model_rid", "fault_id", "fault_bus",
    "fault_type", "fault_phases", "rule_id", "selector", "component_id",
    "channel", "plot_index", "metric", "window_kind", "window_s",
    "expected_window_s", "actual_sample_window_s", "value", "unit", "limit_unit", "min",
    "max", "min_inclusive", "max_inclusive", "limit_source", "status",
    "reason", "excess", "source_field",
)


def object_or_empty(value):
    return value if isinstance(value, dict) else {}


def finite(value):
    return type(value) in (int, float) and -sys.float_info.max <= value <= sys.float_info.max


def valid_window(value):
    return (isinstance(value, list) and len(value) == 2
            and all(finite(bound) for bound in value) and value[0] < value[1])


def nonempty(value):
    return isinstance(value, str) and bool(value.strip())


def read_json(path):
    # Treat non-finite numbers as missing and keep the rest of the batch usable.
    def decimal(text):
        value = float(text)
        return value if math.isfinite(value) else None

    return json.loads(path.read_bytes(), parse_constant=lambda _: None, parse_float=decimal)


def load_rules(path):
    config = read_json(path)
    rules = object_or_empty(config).get("rules")
    if not isinstance(rules, list) or not rules:
        raise ValueError("Rules file must contain a nonempty rules array")
    seen = set()
    for index, rule in enumerate(rules):
        if not isinstance(rule, dict) or not nonempty(rule.get("id")):
            raise ValueError(f"Rule {index + 1} requires a nonempty string id")
        if rule["id"] in seen:
            raise ValueError(f"Duplicate rule id: {rule['id']}")
        seen.add(rule["id"])
    return rules


def rule_error(rule):
    if rule.keys() - RULE_FIELDS:
        return "unknown_rule_field"
    if not nonempty(rule.get("metric")) or rule["metric"] not in METRICS:
        return "unsupported_metric"
    if not nonempty(rule.get("unit")):
        return "missing_limit_unit"
    if not nonempty(rule.get("limit_source")):
        return "missing_limit_source"
    bounds = [rule[k] for k in ("min", "max") if k in rule]
    if not bounds:
        return "missing_threshold"
    if not all(finite(value) and value >= 0 for value in bounds):
        return "invalid_threshold"
    if any(type(rule.get(k, True)) is not bool for k in ("min_inclusive", "max_inclusive", "all_channels")):
        return "invalid_boolean_option"
    if len(bounds) == 2 and (bounds[0] > bounds[1] or (
        bounds[0] == bounds[1] and not (rule.get("min_inclusive", True) and rule.get("max_inclusive", True))
    )):
        return "invalid_threshold_range"
    if "window" in rule and not valid_window(rule["window"]):
        return "invalid_window"
    if any(not nonempty(rule[k]) for k in SELECTORS - {"plot_index"} if k in rule):
        return "invalid_selector"
    if "plot_index" in rule and (type(rule["plot_index"]) is not int or rule["plot_index"] < 0):
        return "invalid_selector"
    return None


def source_matches(channel, rule):
    source = object_or_empty(channel.get("source"))
    actual = {"channel": channel.get("channel"), "plot_index": channel.get("plot_index"),
              "component_id": source.get("component_id")}
    return all(actual[k] == rule[k] for k in actual if k in rule)


def screen_channel(row, channel, index, rule, window):
    analysis = object_or_empty(channel.get("analysis"))
    source = object_or_empty(channel.get("source"))
    unit = object_or_empty(channel.get("unit")).get("normalized_unit")
    value = analysis.get(rule["metric"])
    window_kind = METRICS[rule["metric"]]
    sample_keys = [f"{window_kind}_{end}" for end in ("start", "end")]
    actual = [analysis.get(key) for key in sample_keys]
    row = {**row, "component_id": source.get("component_id"), "unit": unit,
           "channel": channel.get("channel"), "plot_index": channel.get("plot_index"),
           "value": value if finite(value) else None, "window_kind": window_kind,
           "window_s": window if valid_window(window) else None,
           "actual_sample_window_s": actual if valid_window(actual) else None,
           "source_field": f"channels[{index}].analysis.{rule['metric']}"}
    if analysis.get("method") != "direct_current_channel":
        return {**row, "reason": "unsupported_channel_method"}
    if window_kind == "steady_fault_window" and analysis.get("steady_fault_window_issue"):
        return {**row, "reason": "insufficient_samples"}
    if not finite(value) or value < 0:
        return {**row, "reason": "missing_or_invalid_metric"}
    if not valid_window(window):
        return {**row, "reason": "missing_or_invalid_window"}
    requested = analysis.get("steady_fault_requested_window_s")
    if window_kind == "steady_fault_window" and requested is not None:
        if not valid_window(requested) or any(
            not math.isclose(a, b, rel_tol=0, abs_tol=1e-9) for a, b in zip(requested, window)
        ):
            return {**row, "reason": "analysis_window_conflict"}
    if "window" in rule and any(not math.isclose(a, b, rel_tol=0, abs_tol=1e-9)
                                for a, b in zip(rule["window"], window)):
        return {**row, "reason": "window_mismatch"}
    count = analysis.get(f"{window_kind}_sample_count")
    if count is not None and (type(count) is not int or count < 2):
        return {**row, "reason": "insufficient_samples"}
    if any(key in analysis for key in sample_keys):
        if not valid_window(actual):
            return {**row, "reason": "invalid_sample_window"}
        # First and last samples can fall inside the requested interval.
        if actual[0] < window[0] - 1e-9 or actual[1] > window[1] + 1e-9:
            return {**row, "reason": "sample_window_mismatch"}
    if not nonempty(unit) or unit != rule["unit"]:
        return {**row, "reason": "unit_mismatch" if nonempty(unit) else "missing_result_unit"}
    upper, lower = rule.get("max"), rule.get("min")
    if upper is not None and (value > upper or value == upper and not row["max_inclusive"]):
        status, excess = "above_limit", value - upper
    elif lower is not None and (value < lower or value == lower and not row["min_inclusive"]):
        status, excess = "below_limit", lower - value
    else:
        status, excess = "within_limits", 0
    return {**row, "status": status, "reason": None, "excess": excess if finite(excess) else None}


def incomplete_result(result):
    for key in ("status", "task_status", "server_status"):
        if key in result:
            state = result[key]
            if not isinstance(state, str) or state.casefold() not in COMPLETE_STATES:
                return True
    return False


def channel_inventory_error(result, channels):
    selection = object_or_empty(result.get("channel_selection"))
    if selection.get("skipped"):
        return "incomplete_channel_coverage"
    summary = object_or_empty(result.get("summary"))
    if "channel_count" in summary:
        count = summary["channel_count"]
        if type(count) is not int or count != len(channels):
            return "channel_count_mismatch"
    for channel in channels:
        if not isinstance(channel, dict) or not nonempty(channel.get("kind")):
            return "invalid_channel_record"
        if channel["kind"] == "current" and not nonempty(channel.get("channel")):
            return "invalid_channel_record"
    return None


def screen_result(path, rules):
    try:
        result = read_json(path)
        error = None if isinstance(result, dict) else "invalid_result"
    except OSError:
        result, error = {}, "unreadable_result"
    except (ValueError, RecursionError):
        result, error = {}, "invalid_result"
    result = object_or_empty(result)
    analysis = object_or_empty(result.get("analysis"))
    identity = {"task_id": result.get("task_id"), "model_rid": result.get("model_rid"),
                "fault_id": analysis.get("target_fault_id"), "fault_bus": analysis.get("fault_bus"),
                "fault_type": analysis.get("fault_type"), "fault_phases": analysis.get("fault_phases")}
    channels = result.get("channels")
    if not error:
        if incomplete_result(result):
            error = "result_not_complete"
        elif not nonempty(identity["task_id"]) or not isinstance(channels, list):
            error = "missing_result_identity_or_channels"
    for name in ("submission", "workspace_submission"):
        receipt = object_or_empty(result.get(name))
        if not error and "task_id" in receipt and receipt["task_id"] != identity["task_id"]:
            error = "task_identity_conflict"
        if not error and name == "submission" and nonempty(result.get("model_rid")):
            source = receipt.get("source")
            if nonempty(source) and source.startswith("model/") and source != result["model_rid"]:
                error = "model_identity_conflict"
    inventory_error = channel_inventory_error(result, channels) if not error else None
    for rule in rules:
        row = {"result_file": str(path.resolve()), **identity, "rule_id": rule["id"],
               "selector": {key: rule[key] for key in sorted(SELECTORS) if key in rule},
               "metric": rule.get("metric"), "limit_unit": rule.get("unit"),
               "expected_window_s": rule.get("window"), "min": rule.get("min"), "max": rule.get("max"),
               "min_inclusive": rule.get("min_inclusive", True),
               "max_inclusive": rule.get("max_inclusive", True), "limit_source": rule.get("limit_source"),
               "status": "undetermined"}
        reason = error or rule_error(rule)
        if not reason and any(identity[k] != rule[k] for k in RESULT_SELECTORS if k in rule):
            reason = "result_selector_mismatch"
        if reason:
            yield {**row, "reason": reason}
            continue
        matches = [(i, c) for i, c in enumerate(channels)
                   if isinstance(c, dict) and c.get("kind") == "current"
                   and nonempty(c.get("channel")) and source_matches(c, rule)]
        if rule.get("all_channels") and inventory_error:
            yield {**row, "reason": inventory_error}
            if not matches:
                continue
        if not matches:
            yield {**row, "reason": "channel_not_found"}
        elif len(matches) > 1 and not rule.get("all_channels"):
            yield {**row, "reason": "ambiguous_channel"}
        else:
            for index, channel in matches:
                yield screen_channel(row, channel, index, rule, analysis.get(METRICS[rule["metric"]]))


def screen_files(result_paths, rules_path, output_dir):
    rules = load_rules(rules_path)
    rows = [row for path in result_paths for row in screen_result(path, rules)]
    counts = {status: sum(row["status"] == status for row in rows) for status in STATUS}
    report = {"status": "screened", "rules_file": str(rules_path.resolve()),
              "counts": counts, "rows": rows}
    output_dir.mkdir(parents=True)
    json_path = output_dir / "screening.json"
    csv_path = output_dir / "screening.csv"
    json_path.write_text(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    with csv_path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=FIELDS)
        writer.writeheader()
        for row in rows:
            writer.writerow({key: json.dumps(value, ensure_ascii=False) if isinstance(value, (dict, list))
                             else value for key, value in row.items()})
    return {"status": "screened", "counts": counts, "json": str(json_path), "csv": str(csv_path)}
