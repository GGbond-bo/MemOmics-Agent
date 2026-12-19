# MemOmics patch (2026-12-19): keep package import lightweight. Importing
# ``biomni.tool.<module>`` must not eagerly import ``biomni.utils`` (which pulls
# langchain_core and other optional stacks unrelated to the selected action).
def __getattr__(name):
    if name == "get_tool_decorated_functions":
        from biomni.utils import get_tool_decorated_functions
        return get_tool_decorated_functions
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
