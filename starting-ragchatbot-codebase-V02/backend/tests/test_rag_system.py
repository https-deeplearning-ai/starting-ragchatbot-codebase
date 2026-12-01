"""Part 3 - how RAGSystem handles content-related queries, end to end.

Real stack: RAGSystem -> AIGenerator -> ToolManager -> CourseSearchTool -> real
VectorStore (a copy of backend/chroma_db). Only the Anthropic client is faked,
scripted to behave like Claude deciding to call the tool.
"""
import pytest

from conftest import response, text_block, tool_use_block
from config import Config


@pytest.fixture
def rag(real_store, chroma_copy, patch_anthropic, monkeypatch):
    """Factory: build a RAGSystem over the real data with a scripted Claude."""
    def build(script):
        fake = patch_anthropic(script)
        cfg = Config()
        cfg.CHROMA_PATH = chroma_copy
        cfg.ANTHROPIC_API_KEY = "test-key"
        from rag_system import RAGSystem
        return RAGSystem(cfg), fake
    return build


def search_script(final="MCP is a protocol.", **tool_input):
    tool_input.setdefault("query", "What is MCP?")
    return [response(tool_use_block("search_course_content", tool_input)), response(text_block(final))]


class TestContentQuery:
    def test_returns_answer_and_sources(self, rag):
        system, _ = rag(search_script(course_name="MCP", lesson_number=1))
        answer, sources = system.query("What is MCP?")
        assert answer == "MCP is a protocol."
        assert sources and sources[0]["text"].startswith("MCP: Build Rich-Context AI Apps with Anthropic - Lesson 1")
        assert sources[0]["url"].startswith("https://")

    def test_real_course_text_reaches_claude(self, rag):
        system, fake = rag(search_script(course_name="MCP"))
        system.query("What is MCP?")
        tool_result = fake.calls[1]["messages"][2]["content"][0]["content"]
        assert tool_result.startswith("[MCP: Build Rich-Context AI Apps with Anthropic")
        assert not tool_result.startswith(("Search error", "No relevant", "No course"))

    def test_both_tools_are_offered_to_claude(self, rag):
        system, fake = rag(search_script())
        system.query("What is MCP?")
        names = {t["name"] for t in fake.calls[0]["tools"]}
        assert names == {"search_course_content", "get_course_outline"}

    def test_query_is_wrapped_in_prompt(self, rag):
        system, fake = rag(search_script())
        system.query("What is MCP?")
        assert "What is MCP?" in fake.calls[0]["messages"][0]["content"]

    def test_content_question_costs_two_api_calls(self, rag):
        system, fake = rag(search_script())
        system.query("What is MCP?")
        assert len(fake.calls) == 2

    def test_unknown_course_is_reported_to_claude_not_raised(self, rag):
        system, fake = rag(search_script(final="No such course.", course_name="Underwater Basket Weaving 101xyz"))
        # The catalog lookup is a nearest-neighbour search, so it ALWAYS resolves to
        # some course. Either way, the call must not raise.
        answer, _ = system.query("tell me about basket weaving")
        assert answer == "No such course."

    def test_empty_lesson_result_is_passed_through(self, rag):
        system, fake = rag(search_script(final="Nothing there.", course_name="MCP", lesson_number=999))
        system.query("lesson 999?")
        assert fake.calls[1]["messages"][2]["content"][0]["content"] == \
            "No relevant content found in course 'MCP' in lesson 999."

    def test_outline_query(self, rag):
        script = [response(tool_use_block("get_course_outline", {"course_title": "MCP"})),
                  response(text_block("outline"))]
        system, fake = rag(script)
        answer, _ = system.query("What lessons are in the MCP course?")
        tool_result = fake.calls[1]["messages"][2]["content"][0]["content"]
        assert answer == "outline"
        assert tool_result.startswith("Course: MCP: Build Rich-Context AI Apps with Anthropic")
        assert "Lesson 0:" in tool_result


class TestSequentialTools:
    """Outline lookup then search, over the real data (only Claude is scripted)."""

    @staticmethod
    def pick_lesson(real_store):
        title = real_store.get_existing_course_titles()[0]
        outline = real_store.get_course_outline(title)
        lesson = outline["lessons"][min(4, len(outline["lessons"]) - 1)]
        return title, lesson["lesson_title"]

    def test_outline_then_search_flows_real_data_between_rounds(self, rag, real_store):
        course, lesson_title = self.pick_lesson(real_store)
        script = [
            response(tool_use_block("get_course_outline", {"course_title": course}, id="o")),
            response(tool_use_block("search_course_content", {"query": lesson_title}, id="s")),
            response(text_block("final")),
        ]
        system, fake = rag(script)
        answer, sources = system.query("Find a course on the same topic as lesson 4 of that course")

        assert answer == "final"
        assert len(fake.calls) == 3
        assert [fake.has_tools(i) for i in range(3)] == [True, True, False]
        outline_result = fake.tool_results(1)[0]["content"]
        assert outline_result.startswith(f"Course: {course}") and lesson_title in outline_result
        search_result = fake.tool_results(2)[0]["content"]
        assert not search_result.startswith(("Search error", "No relevant", "No course"))
        assert [r["tool_use_id"] for r in fake.tool_results(2)] == ["s"]
        assert sources  # from the last search

    def test_sources_reset_after_sequential_query(self, rag, real_store):
        course, lesson_title = self.pick_lesson(real_store)
        script = [
            response(tool_use_block("get_course_outline", {"course_title": course}, id="o")),
            response(tool_use_block("search_course_content", {"query": lesson_title}, id="s")),
            response(text_block("final")),
            response(text_block("4")),
        ]
        system, _ = rag(script)
        system.query("sequential question")
        assert system.query("What is 2+2?")[1] == []


class TestSessionsAndSources:
    def test_general_question_uses_no_tool_and_has_no_sources(self, rag):
        system, fake = rag([response(text_block("4"))])
        answer, sources = system.query("What is 2+2?")
        assert (answer, sources) == ("4", [])
        assert len(fake.calls) == 1

    def test_sources_do_not_leak_into_next_query(self, rag):
        system, _ = rag(search_script(course_name="MCP") + [response(text_block("4"))])
        system.query("What is MCP?")
        _, sources = system.query("What is 2+2?")
        assert sources == []

    def test_exchange_saved_and_replayed_as_history(self, rag):
        system, fake = rag(search_script() + [response(text_block("second"))])
        sid = system.session_manager.create_session()
        system.query("first question", sid)
        system.query("follow up", sid)
        assert "first question" in fake.calls[2]["system"]
        assert "MCP is a protocol." in fake.calls[2]["system"]

    def test_history_stores_raw_question_not_wrapped_prompt(self, rag):
        system, _ = rag(search_script())
        sid = system.session_manager.create_session()
        system.query("What is MCP?", sid)
        hist = system.session_manager.get_conversation_history(sid)
        assert "Answer this question about course materials" not in hist


class TestFailureModes:
    def test_api_error_propagates_to_caller(self, rag):
        """RAGSystem does not catch API errors; app.py turns them into HTTP 500,
        which script.js shows as 'Query failed'. This test documents that path."""
        system, _ = rag([RuntimeError("401 invalid x-api-key")])
        with pytest.raises(RuntimeError, match="401"):
            system.query("What is MCP?")

    def test_search_tool_exception_does_not_become_http_500(self, rag, monkeypatch):
        """A store failure inside the tool must not crash the whole query."""
        system, _ = rag(search_script(final="recovered", course_name="MCP"))

        def boom(**kw):
            raise RuntimeError("chroma exploded")
        monkeypatch.setattr(system.vector_store, "search", boom)
        answer, _ = system.query("What is MCP?")
        assert answer == "recovered"

    def test_hallucinated_tool_parameter_does_not_become_http_500(self, rag):
        system, _ = rag(search_script(final="recovered", course_name="MCP", max_results=3))
        answer, _ = system.query("What is MCP?")
        assert answer == "recovered"


class TestLiveApi:
    """Hits the real Anthropic API. Skipped when no key is configured."""

    @pytest.fixture
    def live(self, chroma_copy, real_store):
        from config import Config
        cfg = Config()
        if not cfg.ANTHROPIC_API_KEY.strip():
            pytest.skip("no ANTHROPIC_API_KEY")
        cfg.CHROMA_PATH = chroma_copy
        from rag_system import RAGSystem
        return RAGSystem(cfg)

    def test_live_content_question(self, live):
        answer, sources = live.query("What is MCP, according to the MCP course?")
        assert answer.strip()
        assert sources
