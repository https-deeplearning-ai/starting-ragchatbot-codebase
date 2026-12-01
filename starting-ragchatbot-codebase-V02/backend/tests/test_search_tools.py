"""Part 1 - CourseSearchTool.execute() (and its siblings in search_tools.py).

Unit tests use a mocked VectorStore to pin down formatting/branching.
Integration tests run the same method against the real ChromaDB content.
"""
from unittest.mock import MagicMock

import pytest

from search_tools import CourseOutlineTool, CourseSearchTool, ToolManager
from vector_store import SearchResults


def make_results(docs, metas):
    return SearchResults(documents=docs, metadata=metas, distances=[0.1] * len(docs))


@pytest.fixture
def store():
    s = MagicMock()
    s.get_lesson_link.return_value = "https://example.com/lesson"
    return s


# ---------------------------------------------------------------- unit ----
class TestExecuteUnit:
    def test_forwards_all_arguments_to_store(self, store):
        store.search.return_value = make_results(["x"], [{"course_title": "C", "lesson_number": 1}])
        CourseSearchTool(store).execute("q", course_name="MCP", lesson_number=2)
        store.search.assert_called_once_with(query="q", course_name="MCP", lesson_number=2)

    def test_formats_header_and_body(self, store):
        store.search.return_value = make_results(
            ["body text"], [{"course_title": "Course A", "lesson_number": 3}]
        )
        out = CourseSearchTool(store).execute("q")
        assert out == "[Course A - Lesson 3]\nbody text"

    def test_header_without_lesson_number(self, store):
        store.search.return_value = make_results(["b"], [{"course_title": "Course A", "lesson_number": None}])
        assert CourseSearchTool(store).execute("q").startswith("[Course A]\n")

    def test_lesson_zero_is_not_dropped(self, store):
        # Lesson 0 is falsy - make sure it is still shown in the header
        store.search.return_value = make_results(["b"], [{"course_title": "C", "lesson_number": 0}])
        assert "Lesson 0" in CourseSearchTool(store).execute("q")

    def test_store_error_is_returned_verbatim(self, store):
        store.search.return_value = SearchResults.empty("Search error: boom")
        assert CourseSearchTool(store).execute("q") == "Search error: boom"

    def test_unknown_course_error_is_returned(self, store):
        store.search.return_value = SearchResults.empty("No course found matching 'zzz'")
        assert "No course found matching 'zzz'" in CourseSearchTool(store).execute("q", course_name="zzz")

    @pytest.mark.parametrize(
        "kwargs, expected",
        [
            ({}, "No relevant content found."),
            ({"course_name": "MCP"}, "No relevant content found in course 'MCP'."),
            ({"lesson_number": 4}, "No relevant content found in lesson 4."),
            ({"course_name": "MCP", "lesson_number": 4}, "No relevant content found in course 'MCP' in lesson 4."),
        ],
    )
    def test_empty_results_message(self, store, kwargs, expected):
        store.search.return_value = make_results([], [])
        assert CourseSearchTool(store).execute("q", **kwargs) == expected

    def test_sources_tracked_with_lesson_link(self, store):
        store.search.return_value = make_results(["a"], [{"course_title": "C", "lesson_number": 2}])
        tool = CourseSearchTool(store)
        tool.execute("q")
        assert tool.last_sources == [{"text": "C - Lesson 2", "url": "https://example.com/lesson"}]
        store.get_lesson_link.assert_called_once_with("C", 2)

    def test_sources_deduplicated(self, store):
        meta = {"course_title": "C", "lesson_number": 2}
        store.search.return_value = make_results(["a", "b", "c"], [meta, meta, meta])
        tool = CourseSearchTool(store)
        tool.execute("q")
        assert len(tool.last_sources) == 1

    def test_link_not_leaked_into_text_sent_to_claude(self, store):
        store.search.return_value = make_results(["a"], [{"course_title": "C", "lesson_number": 2}])
        assert "https://" not in CourseSearchTool(store).execute("q")

    def test_missing_metadata_does_not_crash(self, store):
        store.search.return_value = make_results(["a"], [{}])
        assert "[unknown]" in CourseSearchTool(store).execute("q")


class TestToolDefinitions:
    def test_search_tool_definition_is_valid_anthropic_schema(self, store):
        d = CourseSearchTool(store).get_tool_definition()
        assert d["name"] == "search_course_content"
        assert d["input_schema"]["type"] == "object"
        assert d["input_schema"]["required"] == ["query"]
        assert set(d["input_schema"]["properties"]) == {"query", "course_name", "lesson_number"}

    def test_outline_tool_definition(self, store):
        d = CourseOutlineTool(store).get_tool_definition()
        assert d["name"] == "get_course_outline"
        assert d["input_schema"]["required"] == ["course_title"]

    def test_tool_manager_registers_and_dispatches(self, store):
        store.search.return_value = make_results(["a"], [{"course_title": "C", "lesson_number": 1}])
        tm = ToolManager()
        tm.register_tool(CourseSearchTool(store))
        assert [d["name"] for d in tm.get_tool_definitions()] == ["search_course_content"]
        assert "[C - Lesson 1]" in tm.execute_tool("search_course_content", query="q")
        assert tm.execute_tool("nope") == "Tool 'nope' not found"

    def test_tool_manager_ignores_unexpected_kwargs(self, store):
        # If Claude invents a parameter it is dropped rather than raising
        store.search.return_value = make_results(["a"], [{"course_title": "C", "lesson_number": 1}])
        tm = ToolManager()
        tm.register_tool(CourseSearchTool(store))
        assert "[C - Lesson 1]" in tm.execute_tool("search_course_content", query="q", bogus=1)

    def test_tool_manager_raises_tool_execution_error_on_crash(self, store):
        from search_tools import ToolExecutionError
        store.search.side_effect = RuntimeError("chroma exploded")
        tm = ToolManager()
        tm.register_tool(CourseSearchTool(store))
        with pytest.raises(ToolExecutionError, match="chroma exploded"):
            tm.execute_tool("search_course_content", query="q")

    def test_normal_misses_are_results_not_errors(self, store):
        store.search.return_value = make_results([], [])
        tm = ToolManager()
        tm.register_tool(CourseSearchTool(store))
        assert tm.execute_tool("search_course_content", query="q") == "No relevant content found."

    def test_get_and_reset_sources(self, store):
        store.search.return_value = make_results(["a"], [{"course_title": "C", "lesson_number": 1}])
        tm = ToolManager()
        tm.register_tool(CourseSearchTool(store))
        tm.execute_tool("search_course_content", query="q")
        assert tm.get_last_sources()
        tm.reset_sources()
        assert tm.get_last_sources() == []


class TestOutlineToolUnit:
    def test_formats_outline(self, store):
        store.get_course_outline.return_value = {
            "title": "T", "course_link": "http://c",
            "lessons": [{"lesson_number": 0, "lesson_title": "Intro"}, {"lesson_number": 1, "lesson_title": "Next"}],
        }
        out = CourseOutlineTool(store).execute("T")
        assert out.splitlines() == ["Course: T", "Link: http://c", "Lessons (2):", "Lesson 0: Intro", "Lesson 1: Next"]

    def test_not_found(self, store):
        store.get_course_outline.return_value = None
        assert CourseOutlineTool(store).execute("zzz") == "No course found matching 'zzz'"


# --------------------------------------------------------- integration ----
class TestExecuteAgainstRealStore:
    def test_plain_query_returns_formatted_content(self, real_store):
        tool = CourseSearchTool(real_store)
        out = tool.execute("What is MCP?")
        assert out and not out.startswith(("Search error", "No relevant", "No course"))
        assert out.startswith("[")  # "[<course> - Lesson N]" header
        assert tool.last_sources

    def test_course_name_partial_match(self, real_store):
        out = CourseSearchTool(real_store).execute("what are tools", course_name="MCP")
        assert "[MCP: Build Rich-Context AI Apps with Anthropic" in out
        # every returned chunk must belong to the resolved course
        for line in (l for l in out.splitlines() if l.startswith("[")):
            assert line.startswith("[MCP:")

    def test_course_and_lesson_filter(self, real_store):
        out = CourseSearchTool(real_store).execute("MCP", course_name="MCP", lesson_number=1)
        headers = [l for l in out.splitlines() if l.startswith("[")]
        assert headers and all(h.endswith("Lesson 1]") for h in headers)

    def test_unknown_lesson_gives_empty_message(self, real_store):
        out = CourseSearchTool(real_store).execute("anything", course_name="MCP", lesson_number=999)
        assert out == "No relevant content found in course 'MCP' in lesson 999."

    def test_sources_carry_lesson_url(self, real_store):
        tool = CourseSearchTool(real_store)
        tool.execute("MCP", course_name="MCP", lesson_number=1)
        assert tool.last_sources[0]["url"].startswith("https://")

    def test_results_limited_to_max_results(self, real_store):
        out = CourseSearchTool(real_store).execute("course")
        assert len([l for l in out.splitlines() if l.startswith("[")]) <= real_store.max_results

    def test_outline_tool_real(self, real_store):
        out = CourseOutlineTool(real_store).execute("MCP")
        assert out.startswith("Course: MCP: Build Rich-Context AI Apps with Anthropic")
        assert "Lesson 1:" in out
