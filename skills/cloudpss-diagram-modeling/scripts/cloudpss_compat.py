"""Backport diagram and expression handling for CloudPSS 5.0.7 in this process."""

from importlib.metadata import version


def apply_compat():
    if version("cloudpss") != "5.0.7":
        return

    from cloudpss.model.check.scope import Scope
    from cloudpss.model.implements.component import Component
    from mirascript import Uninitialized

    if not hasattr(Scope, "__getitem__"):
        def read_variable(self, key):
            value = self.get(key)
            if value is Uninitialized:
                raise KeyError(f"Key '{key}' not found in scope")
            return value

        Scope.__getitem__ = read_variable

    original_init = Component.__init__
    if getattr(original_init, "_diagram_defaults", False):
        return

    def init_component(self, diagram=None):
        original_init(self, {} if diagram is None else diagram)
        for field in ("context", "style"):
            if self.__dict__.get(field) is None:
                self.__dict__[field] = {}

    init_component._diagram_defaults = True
    Component.__init__ = init_component
