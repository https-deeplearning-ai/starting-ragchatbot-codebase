"""Part 2 - does AIGenerator correctly call for the search tools (sequentially)?

The Anthropic client is replaced by FakeAnthropic (see conftest) so the exact
requests AIGenerator sends can be inspected, with no network. Tests assert on
external behaviour only: API requests made, tools executed, text returned.
"""
from unittest.mock import MagicMock

import pytest

from ai_generator import AIGenerator
from conftest import assert_valid_pairing, response, text_block, tool_use_block
from search_tools import CourseSearchTool, ToolManager
from vector_store import SearchResults

TOOLS = [{"name": "search_course_content", "description": "d",
          "input_schema": {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]}}]


@pytest.fixture
def tool_manager():
    store = MagicMock()
    store.search.return_value = SearchResults(
        documents=["MCP lets models talk to tools."],
        metadata=[{"course_title": "MCP Course", "lesson_number": 1}],
        distances=[0.1],
    )
    store.get_lesson_link.return_value = None
    tm = ToolManager()
    tm.register_tool(CourseSearchTool(store))
    return tm


def tm_with(*effects):
    """Mock tool manager; each execute_tool call yields the next result or raises the next exception."""
    tm = MagicMock()
    tm.execute_tool.side_effect = list(effects)
    return tm


def make_gen(patch_anthropic, script):
    fake = patch_anthropic(script)
    return AIGenerator("key", "claude-sonnet-5-5"), fake


def search(query="x", id="t1"):
    return tool_use_block("search_course_content", {"query": query}, id=id)


def outline(title="X", id="t1"):
    return tool_use_block("get_course_outline", {"course_title": title}, id=id)


class TestRequestShape:
    def test_tools_and_tool_choice_sent_on_first_call(self, patch_anthropic):
        gen, fake = make_gen(patch_anthropic, [response(text_block("hi"))])
        gen.generate_response("q", tools=TOOLS, tool_manager=MagicMock())
        first = fake.calls[0]
        assert first["tools"] == TOOLS
        assert first["tool_choice"] == {"type": "auto"}
        assert first["model"] == "claude-sonnet-5-5"
        assert first["messages"] == [{"role": "user", "content": "q"}]

    def test_no_tools_key_when_none_given(self, patch_anthropic):
        gen, fake = make_gen(patch_anthropic, [response(text_block("hi"))])
        gen.generate_response("q")
        assert "tools" not in fake.calls[0] and "tool_choice" not in fake.calls[0]

    def test_history_injected_into_system_prompt(self, patch_anthropic):
        gen, fake = make_gen(patch_anthropic, [response(text_block("hi"))])
        gen.generate_response("q", conversation_history="User: a\nAssistant: b")
        assert "Previous conversation:\nUser: a\nAssistant: b" in fake.calls[0]["system"]

    def test_max_tokens_leaves_room_for_answer(self, patch_anthropic):
        gen, fake = make_gen(patch_anthropic, [response(text_block("hi"))])
        gen.generate_response("q")
        assert fake.calls[0]["max_tokens"] >= 500


class TestSystemPrompt:
    def test_names_both_tools(self):
        assert "search_course_content" in AIGenerator.SYSTEM_PROMPT
        assert "get_course_outline" in AIGenerator.SYSTEM_PROMPT

    def test_allows_two_sequential_calls_not_one(self):
        prompt = AIGenerator.SYSTEM_PROMPT
        assert "One tool call per query" not in prompt
        assert "2 sequential tool calls" in prompt


class TestDirectAnswer:
    def test_returns_text_without_calling_tool(self, patch_anthropic):
        tm = MagicMock()
        gen, fake = make_gen(patch_anthropic, [response(text_block("Paris."))])
        assert gen.generate_response("capital of France?", tools=TOOLS, tool_manager=tm) == "Paris."
        assert len(fake.calls) == 1
        tm.execute_tool.assert_not_called()

    def test_thinking_blocks_are_skipped(self, patch_anthropic):
        from types import SimpleNamespace
        thinking = SimpleNamespace(type="thinking", thinking="hmm")
        gen, _ = make_gen(patch_anthropic, [response(thinking, text_block("answer"))])
        assert gen.generate_response("q") == "answer"

    def test_tool_use_without_tool_manager_does_not_crash(self, patch_anthropic):
        gen, fake = make_gen(patch_anthropic, [response(search())])
        assert gen.generate_response("q", tools=TOOLS, tool_manager=None) == ""
        assert len(fake.calls) == 1


class TestSingleRound:
    def test_executes_requested_tool_with_claudes_arguments(self, patch_anthropic):
        tm = tm_with("RESULT")
        gen, _ = make_gen(patch_anthropic, [
            response(tool_use_block("search_course_content",
                                    {"query": "what is MCP", "course_name": "MCP", "lesson_number": 1})),
            response(text_block("final")),
        ])
        gen.generate_response("q", tools=TOOLS, tool_manager=tm)
        tm.execute_tool.assert_called_once_with(
            "search_course_content", query="what is MCP", course_name="MCP", lesson_number=1)

    def test_followup_carries_tool_result_and_keeps_tools(self, patch_anthropic, tool_manager):
        gen, fake = make_gen(patch_anthropic, [
            response(text_block("Let me search."), search("MCP", id="toolu_abc")),
            response(text_block("MCP connects models to tools.")),
        ])
        out = gen.generate_response("q", tools=TOOLS, tool_manager=tool_manager)
        assert out == "MCP connects models to tools."
        assert len(fake.calls) == 2

        # Round 1 of 2: Claude may still ask for another tool
        assert fake.has_tools(1) and fake.calls[1]["tools"] == TOOLS
        assert fake.roles(1) == ["user", "assistant", "user"]
        (result,) = fake.tool_results(1)
        assert result["tool_use_id"] == "toolu_abc"
        assert "MCP lets models talk to tools." in result["content"]

    def test_text_before_tool_call_is_not_returned(self, patch_anthropic, tool_manager):
        gen, _ = make_gen(patch_anthropic, [
            response(text_block("preamble"), search()),
            response(text_block("final only")),
        ])
        assert gen.generate_response("q", tools=TOOLS, tool_manager=tool_manager) == "final only"

    def test_multiple_tool_calls_in_one_round_share_one_user_message(self, patch_anthropic, tool_manager):
        gen, fake = make_gen(patch_anthropic, [
            response(search("a", id="t1"), search("b", id="t2")),
            response(text_block("done")),
        ])
        gen.generate_response("q", tools=TOOLS, tool_manager=tool_manager)
        assert [r["tool_use_id"] for r in fake.tool_results(1)] == ["t1", "t2"]
        assert fake.roles(1) == ["user", "assistant", "user"]
        assert_valid_pairing(fake.calls[1])


class TestSequentialRounds:
    def test_two_rounds_outline_then_search(self, patch_anthropic):
        tm = tm_with("Course: X\nLesson 4: Vector Search", "search hit")
        gen, fake = make_gen(patch_anthropic, [
            response(outline("X", id="a")),
            response(search("Vector Search", id="b")),
            response(text_block("Course Y covers it.")),
        ])
        out = gen.generate_response("q", tools=TOOLS, tool_manager=tm)

        assert out == "Course Y covers it."
        assert len(fake.calls) == 3
        names = [c.args[0] for c in tm.execute_tool.call_args_list]
        assert names == ["get_course_outline", "search_course_content"]
        assert tm.execute_tool.call_args_list[1].kwargs == {"query": "Vector Search"}

        assert fake.roles(0) == ["user"]
        assert fake.roles(1) == ["user", "assistant", "user"]
        assert fake.roles(2) == ["user", "assistant", "user", "assistant", "user"]
        assert [r["tool_use_id"] for r in fake.tool_results(1)] == ["a"]
        assert [r["tool_use_id"] for r in fake.tool_results(2)] == ["b"]
        # Claude saw the round-1 result before choosing the round-2 query
        assert "Lesson 4: Vector Search" in fake.tool_results(1)[0]["content"]
        for i in range(3):
            assert_valid_pairing(fake.calls[i])

    def test_tools_offered_on_rounds_but_not_on_final_request(self, patch_anthropic):
        gen, fake = make_gen(patch_anthropic, [
            response(outline(id="a")), response(search(id="b")), response(text_block("done")),
        ])
        gen.generate_response("q", tools=TOOLS, tool_manager=tm_with("o", "s"))
        assert [fake.has_tools(i) for i in range(3)] == [True, True, False]
        assert "tool_choice" not in fake.calls[2]

    def test_third_round_is_prevented(self, patch_anthropic):
        """Claude keeps asking for tools: only 2 are run and the 3rd request has no tools."""
        tm = tm_with("r1", "r2", "never")
        gen, fake = make_gen(patch_anthropic, [
            response(search(id="a")), response(search(id="b")), response(search(id="c")),
        ])
        out = gen.generate_response("q", tools=TOOLS, tool_manager=tm)
        assert len(fake.calls) == 3
        assert not fake.has_tools(2)
        assert tm.execute_tool.call_count == 2
        assert out == AIGenerator.NO_ANSWER_MESSAGE  # never blank

    def test_text_after_first_round_ends_loop(self, patch_anthropic):
        tm = tm_with("r1")
        gen, fake = make_gen(patch_anthropic, [response(search(id="a")), response(text_block("A"))])
        assert gen.generate_response("q", tools=TOOLS, tool_manager=tm) == "A"
        assert len(fake.calls) == 2 and tm.execute_tool.call_count == 1

    def test_context_preserved_between_rounds(self, patch_anthropic):
        gen, fake = make_gen(patch_anthropic, [
            response(outline(id="a")), response(search(id="b")), response(text_block("done")),
        ])
        gen.generate_response("original question", tools=TOOLS, tool_manager=tm_with("o", "s"))
        assert fake.calls[1]["messages"][0] == {"role": "user", "content": "original question"}
        assert fake.calls[2]["messages"][:3] == fake.calls[1]["messages"]

    def test_history_and_settings_identical_on_every_request(self, patch_anthropic):
        gen, fake = make_gen(patch_anthropic, [
            response(outline(id="a")), response(search(id="b")), response(text_block("done")),
        ])
        gen.generate_response("q", conversation_history="User: a\nAssistant: b",
                              tools=TOOLS, tool_manager=tm_with("o", "s"))
        for call in fake.calls:
            assert "Previous conversation:\nUser: a\nAssistant: b" in call["system"]
            assert call["system"] == fake.calls[0]["system"]
            assert call["model"] == fake.calls[0]["model"]
            assert call["max_tokens"] == fake.calls[0]["max_tokens"]

    def test_parallel_tools_in_round_one_then_one_in_round_two(self, patch_anthropic):
        tm = tm_with("ra", "rb", "rc")
        gen, fake = make_gen(patch_anthropic, [
            response(search("a", id="a"), search("b", id="b")),
            response(search("c", id="c")),
            response(text_block("done")),
        ])
        assert gen.generate_response("q", tools=TOOLS, tool_manager=tm) == "done"
        assert [c.kwargs["query"] for c in tm.execute_tool.call_args_list] == ["a", "b", "c"]
        assert [r["tool_use_id"] for r in fake.tool_results(1)] == ["a", "b"]
        assert [r["tool_use_id"] for r in fake.tool_results(2)] == ["c"]
        assert len(fake.calls) == 3

    def test_unknown_tool_name_is_a_normal_result_not_a_failure(self, patch_anthropic, tool_manager):
        gen, fake = make_gen(patch_anthropic, [
            response(tool_use_block("nonexistent", {}, id="a")),
            response(search(id="b")),
            response(text_block("done")),
        ])
        assert gen.generate_response("q", tools=TOOLS, tool_manager=tool_manager) == "done"
        assert "not found" in fake.tool_results(1)[0]["content"]
        assert "is_error" not in fake.tool_results(1)[0]
        assert len(fake.calls) == 3  # loop continued

    @pytest.mark.parametrize("miss", ["No course found matching 'X'", "No relevant content found.",
                                      "Search error: boom"])
    def test_nothing_found_strings_do_not_stop_the_loop(self, patch_anthropic, miss):
        gen, fake = make_gen(patch_anthropic, [
            response(search(id="a")), response(search(id="b")), response(text_block("done")),
        ])
        gen.generate_response("q", tools=TOOLS, tool_manager=tm_with(miss, "ok"))
        assert len(fake.calls) == 3 and fake.has_tools(1)


class TestToolFailures:
    def test_exception_in_round_one_stops_loop_and_reports_error(self, patch_anthropic):
        tm = tm_with(TypeError("unexpected keyword 'bogus'"))
        gen, fake = make_gen(patch_anthropic, [
            response(search(id="a")),
            response(text_block("recovered")),  # a 3rd scripted response would raise in FakeAnthropic
        ])
        assert gen.generate_response("q", tools=TOOLS, tool_manager=tm) == "recovered"
        assert len(fake.calls) == 2
        assert not fake.has_tools(1)
        (result,) = fake.tool_results(1)
        assert result["tool_use_id"] == "a"
        assert result["is_error"] is True
        assert result["content"].startswith("Tool error:")

    def test_exception_in_round_two_keeps_both_rounds_and_drops_tools(self, patch_anthropic):
        tm = tm_with("ok", RuntimeError("chroma exploded"))
        gen, fake = make_gen(patch_anthropic, [
            response(outline(id="a")), response(search(id="b")), response(text_block("partial answer")),
        ])
        assert gen.generate_response("q", tools=TOOLS, tool_manager=tm) == "partial answer"
        assert len(fake.calls) == 3
        assert fake.has_tools(1) and not fake.has_tools(2)
        assert fake.roles(2) == ["user", "assistant", "user", "assistant", "user"]
        assert fake.tool_results(2)[0]["is_error"] is True

    def test_failure_in_parallel_round_still_answers_every_tool_use(self, patch_anthropic):
        tm = tm_with("fine", RuntimeError("boom"))
        gen, fake = make_gen(patch_anthropic, [
            response(search("a", id="a"), search("b", id="b")),
            response(text_block("done")),
        ])
        gen.generate_response("q", tools=TOOLS, tool_manager=tm)
        assert [r["tool_use_id"] for r in fake.tool_results(1)] == ["a", "b"]
        assert "is_error" not in fake.tool_results(1)[0]
        assert fake.tool_results(1)[1]["is_error"] is True
        assert not fake.has_tools(1)
        assert_valid_pairing(fake.calls[1])

    def test_real_tool_manager_failure_does_not_kill_request(self, patch_anthropic):
        from search_tools import ToolManager
        store = MagicMock()
        store.search.side_effect = RuntimeError("chroma exploded")
        tm = ToolManager()
        tm.register_tool(CourseSearchTool(store))
        gen, fake = make_gen(patch_anthropic, [response(search(id="a")), response(text_block("recovered"))])
        assert gen.generate_response("q", tools=TOOLS, tool_manager=tm) == "recovered"
        assert fake.tool_results(1)[0]["is_error"] is True

    def test_api_error_in_round_two_propagates(self, patch_anthropic):
        gen, _ = make_gen(patch_anthropic, [response(search(id="a")), RuntimeError("500 from API")])
        with pytest.raises(RuntimeError, match="500"):
            gen.generate_response("q", tools=TOOLS, tool_manager=tm_with("r"))


class TestFinalText:
    def test_empty_text_after_tool_round_gives_fallback(self, patch_anthropic):
        gen, _ = make_gen(patch_anthropic, [response(search(id="a")), response(text_block("  "))])
        out = gen.generate_response("q", tools=TOOLS, tool_manager=tm_with("r"))
        assert out == AIGenerator.NO_ANSWER_MESSAGE

    def test_truncated_answer_after_one_round_is_flagged(self, patch_anthropic):
        gen, _ = make_gen(patch_anthropic, [
            response(search(id="a")), response(text_block("partial"), stop_reason="max_tokens"),
        ])
        out = gen.generate_response("q", tools=TOOLS, tool_manager=tm_with("r"))
        assert out.startswith("partial") and out != "partial"

    def test_truncated_answer_after_two_rounds_is_flagged(self, patch_anthropic):
        gen, _ = make_gen(patch_anthropic, [
            response(search(id="a")), response(search(id="b")),
            response(text_block("partial"), stop_reason="max_tokens"),
        ])
        out = gen.generate_response("q", tools=TOOLS, tool_manager=tm_with("r1", "r2"))
        assert out.startswith("partial") and out != "partial"


class TestCredentials:
    def test_api_key_is_configured(self):
        """Every request fails with 401 (surfaced as 'query failed') if the key is blank."""
        from config import config
        assert config.ANTHROPIC_API_KEY.strip(), "ANTHROPIC_API_KEY is empty - set it in the repo-root .env"

    def test_model_name_is_set(self):
        from config import config
        assert config.ANTHROPIC_MODEL
