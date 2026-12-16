"""Guard the bundled SDK's choice between creation and replacement."""
from copy import deepcopy

from auto_modeling.project_persistence import project_exists
from auto_modeling.project_session import ProjectSession, open_project
from cloudpss.utils import graphql_request
from model_diff import fingerprint, readback_report, require_baseline


def checked_save(model, rid, *, baseline=None, record=None):
    replacing = baseline is not None
    if project_exists(rid) != replacing:
        raise ValueError("Target existence differs from the authorized save operation")
    if replacing:
        if model.toJSON().get("rid") != rid:
            raise ValueError("Replacement candidate must belong to the original target RID")
        remote = open_project(rid).toJSON()
        require_baseline(rid, baseline, remote)
        if fingerprint(model.toJSON()) == baseline:
            return {"status": "unchanged", "rid": rid, "readback_verified": True}, model

    expected = deepcopy(model.toJSON())
    expected["rid"] = rid

    def guarded_request(query, variables, **kwargs):
        if query.lstrip().startswith("mutation"):
            if ("updateModel(" in query and not replacing) or ("createModel(" in query and replacing):
                raise ValueError("Save operation changed during preparation")
            payload = variables["input"]
            if "createModelRevision(" in query:
                for key in ("graphic", "author", "message"):
                    if key in payload:
                        expected["revision"][key] = deepcopy(payload[key])
            else:
                for key in ("tags", "keywords", "permissions", "storage"):
                    if key in payload:
                        value = payload[key]
                        if key in ("tags", "keywords") and isinstance(value, dict):
                            value = value["replace"]
                        expected[key] = deepcopy(value)
            if "updateModel(" in query and replacing:
                require_baseline(rid, baseline, open_project(rid).toJSON())
        return graphql_request(query, variables, **kwargs)

    if record:
        record({"status": "save_started", "rid": rid})
    saved = ProjectSession(model).save_project(rid, requester=guarded_request)
    if saved != rid:
        raise ValueError("Unexpected saved RID; inspect destination before retrying")
    if record:
        record({"status": "saved", "rid": rid, "readback_verified": False})
    expected["revision"]["hash"] = model.revision.hash
    loaded = open_project(saved)
    report = readback_report(expected, loaded.toJSON())
    return {"status": "saved_and_read_back", "rid": rid, "readback_loaded": True, **report}, loaded
