"""Single-process model editing. No workspace, preview files or model exports."""
from copy import deepcopy
import os
from uuid import uuid4

from configure_cloudpss import configure_cloudpss, current_endpoint
from model_diff import check_allowed, fingerprint
from workspace import edit_candidate, get_component_model, get_job_function, model_from_document, open_project


class MemorySession:
    def __init__(self, rid, *, config=None):
        configure_cloudpss(config)
        self.endpoint = current_endpoint()
        self._config = config
        self._token = os.getenv("CLOUDPSS_TOKEN")
        self._baseline = deepcopy(open_project(rid).toJSON())
        if self._baseline.get("rid") != rid:
            raise ValueError("Source identity mismatch")
        self.rid = rid
        self._document = deepcopy(self._baseline)
        self._pending = None
        self._binding = None
        self._save_attempted = False
        self._runs = {}

    def _check_login(self):
        configure_cloudpss(self._config)
        if current_endpoint() != self.endpoint or self._token != os.getenv("CLOUDPSS_TOKEN"):
            raise ValueError("Login changed; reopen the model in a fresh process")

    def inspect(self):
        self._check_login()
        return deepcopy(self._document)

    def preview(self, request, *, allowed, resolve=get_component_model, resolve_job=get_job_function):
        self._check_login()
        self._pending = None
        if request["operation"] == "save_new":
            raise ValueError("Use save() with an explicit target")
        model = model_from_document(self.inspect())
        state = {"prepared_binding": self._binding}
        result = edit_candidate(model, state, request, resolve, resolve_job)
        candidate = deepcopy(model.toJSON())
        paths = check_allowed(self._document, candidate, allowed)
        if not paths:
            if request["operation"] == "configure_current":
                self._binding = deepcopy(result)
            return {"status": "unchanged"}
        key = uuid4().hex
        binding = deepcopy(result) if request["operation"] == "configure_current" else None
        self._pending = (key, candidate, binding)
        return {"status": "preview_required", "preview_id": key, "paths": paths, "changes": result}

    def discard_preview(self):
        self._pending = None

    def apply(self, preview_id):
        self._check_login()
        if not self._pending or preview_id != self._pending[0]:
            raise ValueError("Missing or stale preview")
        _, self._document, self._binding = self._pending
        self._pending = None
        return fingerprint(self._document)

    def _candidate(self):
        self._check_login()
        if self._pending:
            raise ValueError("Resolve the pending preview first")
        return model_from_document(self.inspect())

    def handoff(self):
        model = self._candidate()
        if not self._binding:
            raise ValueError("Configure and confirm the current binding first")
        return model, {"source_rid": self.rid, "endpoint": self.endpoint,
                       "baseline_revision": self._baseline["revision"].get("hash"),
                       "digest": fingerprint(model.toJSON()), "binding": deepcopy(self._binding)}

    def validate(self, **selection):
        from project_task import check
        return check(self._candidate(), **selection)

    def run(self, config_index, job_index):
        from project_task import prepare_run_job, require_calculable, submit_job_plan
        model = self._candidate()
        key = (fingerprint(self._document), config_index, job_index)
        if key in self._runs:
            if self._runs[key] is None:
                raise ValueError("Submission uncertain; inspect remote jobs first")
            return self._runs[key]
        plan = prepare_run_job(model, config_index, job_index)
        require_calculable(self.validate(config_index=config_index, job_index=job_index))
        self._runs[key] = None
        try:
            self._runs[key] = submit_job_plan(plan, start_receiver=False)
        except Exception as exc:
            self._runs[key] = getattr(exc, "job_id", None)
            raise
        return self._runs[key]

    def save(self, target, *, overwrite=False):
        from checked_save import checked_save
        from project_task import require_calculable
        if self._save_attempted:
            raise ValueError("Inspect the previous target and reopen before another save")
        if (target == self.rid) != overwrite:
            raise ValueError("Overwrite applies only to the explicitly authorized source RID")
        model = self._candidate()
        require_calculable(self.validate())
        baseline = fingerprint(self._baseline) if overwrite else None
        self._save_attempted = True
        report, _ = checked_save(model, target, baseline=baseline)
        return report
