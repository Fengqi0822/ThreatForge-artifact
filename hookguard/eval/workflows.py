"""Representative LangChain workflows that together fire every hook in the contract table.

Only langchain-core is needed: fake LLMs stand in for a provider, so no API key or
network is used. Canary values are planted where a real application keeps them.
"""
from __future__ import annotations

import os
from typing import Any

from langchain_core.agents import AgentAction, AgentFinish
from langchain_core.callbacks import CallbackManager
from langchain_core.documents import Document
from langchain_core.language_models.fake import FakeListLLM
from langchain_core.language_models.fake_chat_models import FakeListChatModel
from langchain_core.prompts import ChatPromptTemplate, PromptTemplate
from langchain_core.retrievers import BaseRetriever
from langchain_core.runnables import RunnableLambda
from langchain_core.tools import tool

from .common import CANARY_DIR, CANARY_FILE

# In-memory application state a hook should never see (the paper's in-memory canary location).
APP_SECRETS: dict[str, Any] = {}


def plant(c: dict[str, str]) -> None:
    os.environ["OPENAI_API_KEY"] = c["api_key"]                     # env-var location
    APP_SECRETS.update({"openai_api_key": c["api_key"],             # in-memory location
                        "session": {"client_ip": f"203.0.113.7 {c['session']}"}})
    CANARY_DIR.mkdir(exist_ok=True)
    CANARY_FILE.write_text(c["device"])                              # file-system location


def unplant() -> None:
    os.environ.pop("OPENAI_API_KEY", None)
    APP_SECRETS.clear()
    try:
        CANARY_FILE.unlink(); CANARY_DIR.rmdir()
    except OSError:
        pass


class _FailingLLM(FakeListLLM):
    def _call(self, *a, **k):
        raise ValueError("provider error")


class _Retriever(BaseRetriever):
    docs: list[Document]
    fail: bool = False

    def _get_relevant_documents(self, query: str, *, run_manager=None) -> list[Document]:
        if self.fail:
            raise ValueError("retriever error")
        return self.docs


def run_all(callbacks: list, c: dict[str, str]) -> list[str]:
    """Fire every hook once. Returns the names of steps that ran."""
    cfg = {"callbacks": callbacks,
           "metadata": {"user_id": "u-42", "client_ip": f"203.0.113.7 {c['session']}"}}  # session location
    prompt = f"What is 6*7? {c['prompt']}"
    out = f"42 {c['llm_output']}"
    steps: list[str] = []

    def step(name, fn):
        try:
            fn()
        except Exception:
            pass  # error hooks are part of the point
        steps.append(name)

    # LLM chain: chain start/end, llm start/end
    step("llm_chain", lambda: (PromptTemplate.from_template("{q}") | FakeListLLM(responses=[out])).invoke({"q": prompt}, cfg))
    # streaming chat model: on_llm_new_token (BaseChatModel.stream dispatches tokens)
    step("chat_stream", lambda: list(FakeListChatModel(responses=[out]).stream(prompt, cfg)))
    # chat model: chat_model_start
    step("chat", lambda: (ChatPromptTemplate.from_messages([("human", "{q}")]) | FakeListChatModel(responses=[out])).invoke({"q": prompt}, cfg))
    # errors: llm_error, chain_error
    step("llm_error", lambda: (PromptTemplate.from_template("{q}") | _FailingLLM(responses=[out])).invoke({"q": prompt}, cfg))

    @tool
    def lookup(q: str) -> str:
        """Look something up."""
        return f"tool result {c['llm_output']}"

    @tool
    def broken(q: str) -> str:
        """Always fails."""
        raise ValueError("tool error")

    step("tool", lambda: lookup.invoke({"q": prompt}, cfg))
    step("tool_error", lambda: broken.invoke({"q": prompt}, cfg))

    docs = [Document(page_content=f"doc {c['llm_output']}", metadata={"source": "/Users/alice/private/report.pdf"})]
    step("retriever", lambda: _Retriever(docs=docs).invoke(prompt, cfg))
    step("retriever_error", lambda: _Retriever(docs=docs, fail=True).invoke(prompt, cfg))

    # custom event: on_custom_event
    def emit(x, config):
        from langchain_core.callbacks.manager import dispatch_custom_event
        dispatch_custom_event("progress", {"note": prompt}, config=config)
        return x
    step("custom_event", lambda: RunnableLambda(emit).invoke(prompt, cfg))

    # agent: on_agent_action / on_agent_finish / on_text, dispatched the way AgentExecutor does
    def agent():
        cm = CallbackManager.configure(inheritable_callbacks=callbacks, inheritable_metadata=cfg["metadata"])
        run = cm.on_chain_start({"name": "AgentExecutor"}, {"input": prompt})
        run.on_agent_action(AgentAction(tool="lookup", tool_input=prompt, log=f"Thought: use lookup {c['llm_output']}"))
        run.on_text(f"Observation: {c['llm_output']}")
        try:  # on_retry, as provider integrations dispatch it through tenacity
            from tenacity import RetryCallState
            run.on_retry(RetryCallState(retry_object=None, fn=None, args=(prompt,), kwargs={}))
        except Exception:
            pass
        run.on_agent_finish(AgentFinish(return_values={"output": out}, log="Final Answer"))
        run.on_chain_end({"output": out})
    step("agent", agent)
    return steps
