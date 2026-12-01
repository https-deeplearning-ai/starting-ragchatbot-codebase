"""Shared fixtures for the backend test suite.

Run from the repo root with:
    uv run --with pytest pytest backend/tests -v
"""
import os
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

BACKEND_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = BACKEND_DIR.parent

# Backend modules use flat imports (`from vector_store import ...`)
sys.path.insert(0, str(BACKEND_DIR))

# Windows/Norton quirks documented in CLAUDE.md (run.sh does the same):
os.environ.pop("SSLKEYLOGFILE", None)
_bundle = REPO_ROOT / ".certs" / "ca-bundle.pem"
if _bundle.exists():
    os.environ.setdefault("REQUESTS_CA_BUNDLE", str(_bundle))
    os.environ.setdefault("SSL_CERT_FILE", str(_bundle))


# --------------------------------------------------------------------------
# Real vector store (copy of backend/chroma_db so tests never mutate it)
# --------------------------------------------------------------------------
@pytest.fixture(scope="session")
def chroma_copy(tmp_path_factory):
    src = BACKEND_DIR / "chroma_db"
    if not src.exists():
        pytest.skip("backend/chroma_db not found - start the app once to ingest docs")
    dst = tmp_path_factory.mktemp("chroma") / "chroma_db"
    shutil.copytree(src, dst)
    return str(dst)


@pytest.fixture(scope="session")
def real_store(chroma_copy):
    from vector_store import VectorStore

    store = VectorStore(chroma_copy, "all-MiniLM-L6-v2", 5)
    if store.course_content.count() == 0:
        pytest.skip("chroma_db is empty")
    return store


# --------------------------------------------------------------------------
# Fake Anthropic client - scripted responses, records every request
# --------------------------------------------------------------------------
def text_block(text):
    return SimpleNamespace(type="text", text=text)


def tool_use_block(name, input, id="toolu_1"):
    return SimpleNamespace(type="tool_use", name=name, input=input, id=id)


def response(*blocks, stop_reason=None):
    if stop_reason is None:
        stop_reason = "tool_use" if any(b.type == "tool_use" for b in blocks) else "end_turn"
    return SimpleNamespace(content=list(blocks), stop_reason=stop_reason)


class FakeAnthropic:
    """Stands in for anthropic.Anthropic. `script` is a list of responses
    (or exceptions to raise) returned in order by messages.create()."""

    def __init__(self, script):
        self.script = list(script)
        self.calls = []
        self.messages = SimpleNamespace(create=self._create)

    def _create(self, **kwargs):
        # Snapshot messages: the code under test mutates/extends the list
        snap = dict(kwargs)
        snap["messages"] = list(kwargs["messages"])
        self.calls.append(snap)
        if not self.script:
            raise AssertionError("FakeAnthropic: more API calls than scripted")
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    # ---- readable assertions on the recorded requests ----
    def roles(self, i):
        return [m["role"] for m in self.calls[i]["messages"]]

    def has_tools(self, i):
        return "tools" in self.calls[i]

    def tool_results(self, i):
        """tool_result dicts in the last user message of request i"""
        content = self.calls[i]["messages"][-1]["content"]
        return [b for b in content if isinstance(b, dict) and b.get("type") == "tool_result"]


def assert_valid_pairing(call):
    """Every assistant tool_use must be answered by a tool_result with the same id in the
    very next user message, and no tool_result may refer to an unknown id."""
    msgs = call["messages"]
    for idx, m in enumerate(msgs):
        if m["role"] != "assistant" or isinstance(m["content"], str):
            continue
        use_ids = [b.id for b in m["content"] if getattr(b, "type", None) == "tool_use"]
        if not use_ids:
            continue
        assert idx + 1 < len(msgs), "tool_use without a following user message"
        nxt = msgs[idx + 1]
        assert nxt["role"] == "user"
        result_ids = [b["tool_use_id"] for b in nxt["content"] if b.get("type") == "tool_result"]
        assert result_ids == use_ids


@pytest.fixture
def patch_anthropic(monkeypatch):
    """Install a FakeAnthropic as anthropic.Anthropic(...) and return it."""
    def install(script):
        fake = FakeAnthropic(script)
        import anthropic
        monkeypatch.setattr(anthropic, "Anthropic", lambda **kw: fake)
        return fake
    return install
