"""The model agent's loop, tested against a fake client: no API key, no network, no cost."""
import json
import unittest
from types import SimpleNamespace

from agents_schema_evals.agents import ClaudeAgent, ScriptedAgent, skill_text, system_prompt
from agents_schema_evals.arms import ARMS
from agents_schema_evals.questions import parse_question
from agents_schema_evals.sqlguard import SqlTool
from test_sqlguard import FakeClient, result

QUESTION = parse_question({
    "id": "t-1", "group": "definition", "category": "row_filter", "question": "How many customers?", "shape": "scalar",
    "answer_hint": "a whole number", "gold_sql": "SELECT 1", "decoy_sql": "SELECT 2",
})


def usage(i=100, o=20, cr=0, cw=0):
    return SimpleNamespace(input_tokens=i, output_tokens=o, cache_read_input_tokens=cr, cache_creation_input_tokens=cw)


def text_block(text):
    return SimpleNamespace(type="text", text=text)


def tool_block(sql, id="tu_1"):
    return SimpleNamespace(type="tool_use", id=id, name="execute_sql", input={"sql": sql})


def reply(*blocks, stop="end_turn", u=None):
    return SimpleNamespace(content=list(blocks), stop_reason=stop, usage=u or usage())


class FakeAnthropic:
    def __init__(self, replies):
        self.replies, self.calls = list(replies), []
        self.messages = SimpleNamespace(create=self._create)

    def _create(self, **kwargs):
        self.calls.append(json.loads(json.dumps(kwargs, default=lambda o: "<obj>")))
        nxt = self.replies.pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        return nxt


class PromptTests(unittest.TestCase):
    def test_arm_a_prompt_never_mentions_agents(self):
        self.assertNotIn("AGENTS", system_prompt(ARMS["A"]))

    def test_b_and_s_mention_agents_but_carry_no_skill_and_c_adds_the_shipped_skill_verbatim(self):
        b, c, s = (system_prompt(ARMS[k]) for k in "BCS")
        self.assertIn("AGENTS.ROOT", b)
        self.assertEqual(b, s)
        self.assertNotIn("Agents Schema Analyst", b)
        self.assertTrue(c.startswith(b))
        self.assertIn(skill_text(), c)

    def test_only_the_agents_sentence_and_skill_differ_between_arms(self):
        a, b = system_prompt(ARMS["A"]), system_prompt(ARMS["B"])
        self.assertTrue(b.startswith(a))


class LoopTests(unittest.TestCase):
    def run_agent(self, replies, rows=None, error=None, **kw):
        client = FakeAnthropic(replies)
        agent = ClaudeAgent("claude-sonnet-5-6", client=client, **kw)
        tool = SqlTool(FakeClient(result(["n"], rows or [(7,)]), error=error))
        return agent.run(QUESTION, ARMS["B"], tool, {}), client, tool

    def test_tool_use_then_final_answer(self):
        final = '{"status": "answered", "answer": 7, "sql": "SELECT 7"}'
        traj, client, tool = self.run_agent([reply(tool_block("SELECT 7"), stop="tool_use"), reply(text_block(final))])
        self.assertEqual((traj.final.status, traj.final.answer, traj.turns), ("answered", 7, 2))
        self.assertEqual(len(tool.calls), 1)
        self.assertEqual(traj.usage.input_tokens, 200)
        # the tool result goes back in one user message, and the assistant turn is replayed unchanged
        second = client.calls[1]["messages"]
        self.assertEqual([m["role"] for m in second], ["user", "assistant", "user"])
        self.assertEqual(second[2]["content"][0]["type"], "tool_result")
        self.assertEqual(second[2]["content"][0]["tool_use_id"], "tu_1")

    def test_parallel_tool_calls_are_answered_in_one_message(self):
        two = reply(tool_block("SELECT 1", "a"), tool_block("SELECT 2", "b"), stop="tool_use")
        traj, client, tool = self.run_agent([two, reply(text_block('{"status": "undefined", "answer": null}'))])
        self.assertEqual(len(client.calls[1]["messages"][2]["content"]), 2)
        self.assertEqual(len(tool.calls), 2)
        self.assertEqual(traj.final.status, "undefined")

    def test_request_shape(self):
        _, client, _ = self.run_agent([reply(text_block('{"status": "undefined", "answer": null}'))], effort="high")
        call = client.calls[0]
        self.assertEqual(call["model"], "claude-sonnet-5-6")
        self.assertEqual(call["output_config"], {"effort": "high"})
        self.assertEqual(call["tool_choice"] if "tool_choice" in call else "auto", "auto")  # forced choices 400 on this model
        for banned in ("temperature", "top_p", "top_k", "betas", "fallbacks"):
            self.assertNotIn(banned, call)
        self.assertEqual(call["tools"][0]["name"], "execute_sql")
        self.assertEqual(call["messages"][0]["content"], QUESTION.prompt())

    def test_a_reply_that_is_not_json_gets_one_reminder_then_stops(self):
        traj, client, _ = self.run_agent([reply(text_block("It is seven.")), reply(text_block("Seven."))])
        self.assertEqual(traj.turns, 2)
        self.assertFalse(traj.final.ok)
        self.assertIn("only the JSON", client.calls[1]["messages"][-1]["content"])

    def test_a_reminder_can_rescue_the_answer(self):
        traj, _, _ = self.run_agent([reply(text_block("It is seven.")), reply(text_block('{"status": "answered", "answer": 7}'))])
        self.assertTrue(traj.final.ok)

    def test_turn_limit(self):
        loop = [reply(tool_block("SELECT 1", f"t{i}"), stop="tool_use") for i in range(5)]
        traj, _, _ = self.run_agent(loop, max_turns=3)
        self.assertTrue(traj.turn_limit_hit)
        self.assertEqual(traj.turns, 3)
        self.assertFalse(traj.final.ok)

    def test_refusal_and_api_errors_are_recorded_not_raised(self):
        traj, _, _ = self.run_agent([reply(text_block(""), stop="refusal")])
        self.assertEqual(traj.error, "stop_reason=refusal")
        traj, _, _ = self.run_agent([RuntimeError("overloaded")])
        self.assertIn("overloaded", traj.error)
        self.assertFalse(traj.final.ok)

    def test_a_bad_credential_stops_the_run_instead_of_being_recorded(self):
        from agents_schema_evals.agents import FatalAgentError

        class AuthenticationError(Exception):
            pass

        with self.assertRaises(FatalAgentError):
            self.run_agent([AuthenticationError("401 invalid x-api-key")])

    def test_max_tokens_is_an_error(self):
        traj, _, _ = self.run_agent([reply(text_block("{"), stop="max_tokens")])
        self.assertEqual(traj.error, "stop_reason=max_tokens")

    def test_a_refused_statement_comes_back_as_an_error_result(self):
        _, client, tool = self.run_agent([reply(tool_block("DROP TABLE x"), stop="tool_use"), reply(text_block('{"status": "undefined"}'))])
        self.assertIn("Error:", client.calls[1]["messages"][2]["content"][0]["content"])
        self.assertFalse(tool.calls[0].ok)


class ScriptedTests(unittest.TestCase):
    def test_kinds(self):
        with self.assertRaises(ValueError):
            ScriptedAgent("genius")
        traj = ScriptedAgent("abstain").run(QUESTION, ARMS["A"], SqlTool(FakeClient(result(["n"], [(1,)]))), {})
        self.assertEqual(traj.final.status, "undefined")


class SdkWireTests(unittest.TestCase):
    """The real SDK builds the request and sends it to a local stub server (no internet, no key, no cost), so a
    parameter the SDK does not accept shows up here and not in the first paid run."""

    def test_the_real_sdk_serialises_the_request_as_intended(self):
        import threading
        from http.server import BaseHTTPRequestHandler, HTTPServer

        import anthropic

        seen = []
        body = {
            "id": "msg_1", "type": "message", "role": "assistant", "model": "claude-sonnet-5-6",
            "content": [{"type": "text", "text": '{"status": "undefined", "answer": null, "sql": ""}'}],
            "stop_reason": "end_turn", "stop_sequence": None,
            "usage": {"input_tokens": 10, "output_tokens": 5, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0},
        }

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                seen.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
                payload = json.dumps(body).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, *args):
                pass

        server = HTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            client = anthropic.Anthropic(api_key="test", base_url=f"http://127.0.0.1:{server.server_port}", max_retries=0)
            traj = ClaudeAgent("claude-sonnet-5-6", client=client, effort="medium").run(
                QUESTION, ARMS["C"], SqlTool(FakeClient(result(["n"], [(1,)]))), {}
            )
        finally:
            server.shutdown()
        self.assertEqual(traj.error, "")
        self.assertEqual(traj.final.status, "undefined")
        sent = seen[0]
        self.assertEqual(sent["model"], "claude-sonnet-5-6")
        self.assertEqual(sent["output_config"], {"effort": "medium"})
        self.assertEqual(sent["thinking"], {"type": "adaptive"})
        self.assertEqual(sent["cache_control"], {"type": "ephemeral"})
        self.assertNotIn("temperature", sent)
        self.assertNotIn("tool_choice", sent)
        self.assertIn("Agents Schema Analyst", json.dumps(sent["system"]))
        self.assertEqual(traj.usage.input_tokens, 10)


if __name__ == "__main__":
    unittest.main()


class ClaudeCodeAgentTests(unittest.TestCase):
    """The Claude Code agent against a stub `claude` executable (no login, no quota used)."""

    def stub(self, events, code=0):
        import os
        import stat
        import sys
        import tempfile

        path = os.path.join(tempfile.mkdtemp(), "claude")
        with open(path, "w") as fh:
            fh.write(f"#!{sys.executable}\nimport json, sys\nsys.stdin.read()\nfor e in {events!r}:\n    print(json.dumps(e))\nsys.exit({code})\n")
        os.chmod(path, os.stat(path).st_mode | stat.S_IEXEC)
        return path

    def run_stub(self, events, **kw):
        from agents_schema_evals.agents import ClaudeCodeAgent

        agent = ClaudeCodeAgent("claude-sonnet-5-6", claude_bin=self.stub(events, **kw))
        return agent.run(QUESTION, ARMS["B"], SqlTool(FakeClient(result(["n"], [(1,)]))), {})

    def test_command_holds_the_arm_fixed_and_uses_the_login_not_an_api_key(self):
        from agents_schema_evals.agents import ClaudeCodeAgent

        cmd = ClaudeCodeAgent("claude-sonnet-5-6", effort="high").command(ARMS["C"], "mcp.json")
        self.assertEqual(cmd[cmd.index("--model") + 1], "claude-sonnet-5-6")
        self.assertEqual(cmd[cmd.index("--effort") + 1], "high")
        self.assertEqual(cmd[cmd.index("--system-prompt") + 1], system_prompt(ARMS["C"]))
        self.assertEqual(cmd[cmd.index("--tools") + 1], "")          # no built-in tools
        self.assertIn("--strict-mcp-config", cmd)
        self.assertEqual(cmd[cmd.index("--allowedTools") + 1], "mcp__evalsql__execute_sql")
        self.assertNotIn("--bare", cmd)                              # --bare would skip the login

    def test_parses_the_result_event(self):
        events = [
            {"type": "assistant", "message": {"content": [{"type": "text", "text": "thinking out loud"}]}},
            {"type": "result", "subtype": "success", "is_error": False, "num_turns": 3,
             "result": '{"status": "answered", "answer": 4, "sql": "SELECT 4"}',
             "usage": {"input_tokens": 10, "output_tokens": 50, "cache_read_input_tokens": 1000, "cache_creation_input_tokens": 5}},
        ]
        traj = self.run_stub(events)
        self.assertEqual((traj.final.status, traj.final.answer, traj.turns), ("answered", 4, 3))
        self.assertEqual((traj.usage.output_tokens, traj.usage.cache_read_tokens), (50, 1000))

    def test_a_login_problem_is_fatal_and_other_errors_are_recorded(self):
        from agents_schema_evals.agents import FatalAgentError

        with self.assertRaises(FatalAgentError):
            self.run_stub([{"type": "result", "is_error": True, "result": "Invalid API key · Please run /login"}])
        traj = self.run_stub([{"type": "result", "is_error": True, "result": "overloaded"}])
        self.assertIn("overloaded", traj.error)
        self.assertFalse(traj.final.ok)

    def test_no_result_event_is_an_error(self):
        self.assertIn("no result event", self.run_stub([], code=1).error)
