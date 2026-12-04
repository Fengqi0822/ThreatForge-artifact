"""HookGuard: least-privilege mediation for LangChain monitoring hooks (research prototype)."""
from .contracts import HOOK_CONTRACTS, allowed_domains, granted_params

__all__ = ["HOOK_CONTRACTS", "allowed_domains", "granted_params", "HookGuard"]


def __getattr__(name):  # lazy: importing contracts must not require langchain_core
    if name == "HookGuard":
        from .mediator import HookGuard
        return HookGuard
    raise AttributeError(name)
