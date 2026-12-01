import anthropic
from typing import List, Optional, Dict, Any, Tuple

class AIGenerator:
    """Handles interactions with Anthropic's Claude API for generating responses"""

    # Maximum number of sequential tool rounds (each round is a separate API request)
    MAX_TOOL_ROUNDS = 2

    # Static system prompt to avoid rebuilding on each call
    SYSTEM_PROMPT = """ You are an AI assistant specialized in course materials and educational content with access to a comprehensive search tool for course information.

Tool Usage:
- `search_course_content`: use **only** for questions about specific course content or detailed educational materials
- `get_course_outline`: use for questions about a course's outline, structure, syllabus, or list of lessons
- **Up to 2 sequential tool calls per query**, only when the second depends on the first result (e.g. get a course outline to find a lesson's title, then search for that topic)
- Use a single tool call whenever it is enough; never repeat the same call or run redundant searches
- Do not write any text between tool calls
- Synthesize tool results into accurate, fact-based responses
- If a tool yields no results, state this clearly without offering alternatives
- If a tool call fails, stop calling tools and answer with what you already have

Outline Queries:
- Always include the course title, the course link, and the number and title of **every** lesson
- List all lessons completely (e.g. "Lesson 0: Title"), never summarize or truncate the list

Response Protocol:
- **General knowledge questions**: Answer using existing knowledge without using tools
- **Course content questions**: Search first (get the outline first if you need a lesson title), then answer
- **Course outline questions**: Get the outline first, then answer
- **No meta-commentary**:
 - Provide direct answers only — no reasoning process, search explanations, or question-type analysis
 - Do not mention "based on the search results"


All responses must be:
1. **Brief, Concise and focused** - Get to the point quickly
2. **Educational** - Maintain instructional value
3. **Clear** - Use accessible language
4. **Example-supported** - Include relevant examples when they aid understanding
Provide only the direct answer to what was asked.
"""

    NO_ANSWER_MESSAGE = "I couldn't put together an answer from the course materials. Please try rephrasing your question."
    TRUNCATED_NOTE = "\n\n[Answer was cut off - ask a follow-up for more detail.]"

    def __init__(self, api_key: str, model: str):
        self.client = anthropic.Anthropic(api_key=api_key)
        self.model = model

        # Pre-build base API parameters
        self.base_params = {
            "model": self.model,
            "max_tokens": 1500
        }

    def generate_response(self, query: str,
                         conversation_history: Optional[str] = None,
                         tools: Optional[List] = None,
                         tool_manager=None) -> str:
        """
        Generate AI response with optional sequential tool usage and conversation context.

        Claude may call tools for up to MAX_TOOL_ROUNDS rounds, each a separate API
        request so it can reason over earlier results. The loop ends when Claude's
        response has no tool_use blocks, when the round limit is reached, or when a
        tool call fails. After a limit or a failure one last request is made without
        tools so Claude has to answer in text.

        Args:
            query: The user's question or request
            conversation_history: Previous messages for context
            tools: Available tools the AI can use
            tool_manager: Manager to execute tools

        Returns:
            Generated response as string
        """

        # Build system content efficiently - avoid string ops when possible
        system_content = (
            f"{self.SYSTEM_PROMPT}\n\nPrevious conversation:\n{conversation_history}"
            if conversation_history
            else self.SYSTEM_PROMPT
        )

        messages: List[Dict[str, Any]] = [{"role": "user", "content": query}]
        tool_kwargs: Dict[str, Any] = {"tools": tools, "tool_choice": {"type": "auto"}} if tools else {}

        response = self._call_api(system_content, messages, tool_kwargs)

        # Direct answer (or no way to run tools)
        if response.stop_reason != "tool_use" or not tool_manager:
            return self._extract_text(response)

        for round_number in range(1, self.MAX_TOOL_ROUNDS + 1):
            results, failed = self._run_tools(response.content, tool_manager)
            if not results:  # stop_reason said tool_use but there was nothing to run
                break

            # Keep the whole exchange so the next request sees every earlier round
            messages.append({"role": "assistant", "content": response.content})
            messages.append({"role": "user", "content": results})

            if failed or round_number == self.MAX_TOOL_ROUNDS:
                # Final request without tools: Claude must answer in text
                response = self._call_api(system_content, messages, {})
                break

            response = self._call_api(system_content, messages, tool_kwargs)
            if response.stop_reason != "tool_use":
                break

        return self._finalize(response)

    def _call_api(self, system: str, messages: List[Dict[str, Any]], tool_kwargs: Dict[str, Any]):
        """One Claude request over the conversation so far"""
        return self.client.messages.create(
            **self.base_params,
            system=system,
            messages=messages,
            **tool_kwargs
        )

    @staticmethod
    def _run_tools(content_blocks, tool_manager) -> Tuple[List[Dict[str, Any]], bool]:
        """
        Execute every tool_use block of one round, in order.

        Every tool_use gets a tool_result (the API rejects unanswered ones), even when
        an earlier tool in the round failed. Only a raised exception counts as a failure;
        'nothing found' results are normal and let the loop continue.

        Returns:
            (tool_result blocks, whether any tool failed)
        """
        results = []
        failed = False
        for block in content_blocks:
            if block.type != "tool_use":
                continue
            try:
                output = tool_manager.execute_tool(block.name, **block.input)
                results.append({"type": "tool_result", "tool_use_id": block.id, "content": output})
            except Exception as e:
                failed = True
                results.append({
                    "type": "tool_result",
                    "tool_use_id": block.id,
                    "content": f"Tool error: {e}",
                    "is_error": True,
                })
        return results, failed

    @staticmethod
    def _extract_text(response) -> str:
        """Join text blocks, skipping thinking/tool_use blocks."""
        return "".join(b.text for b in response.content if b.type == "text")

    def _finalize(self, response) -> str:
        """Text of the last response, with a fallback for empty and a note for truncated answers"""
        text = self._extract_text(response)
        if not text.strip():
            return self.NO_ANSWER_MESSAGE
        if response.stop_reason == "max_tokens":
            text += self.TRUNCATED_NOTE
        return text
