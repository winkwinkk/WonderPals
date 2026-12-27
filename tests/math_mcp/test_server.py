import sys
import unittest
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

from anyio import fail_after
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.types import TextContent


REPO_ROOT = Path(__file__).resolve().parents[2]
SERVER_MODULE = "backend.math_mcp.server"
SERVER_NAME = "WonderPals Math MCP Server"
TOOL_NAME = "compare_decimal"
REQUEST_TIMEOUT = timedelta(seconds=10)
SESSION_TIMEOUT = 30


class MathMcpServerTests(unittest.IsolatedAsyncioTestCase):
    async def test_stdio_tool_round_trip(self):
        params = StdioServerParameters(
            command=sys.executable, args=["-B", "-m", SERVER_MODULE], cwd=REPO_ROOT
        )
        with fail_after(SESSION_TIMEOUT), self.assertNoLogs("mcp.client.stdio", level="ERROR"):
            async with (
                stdio_client(params) as streams,
                ClientSession(*streams, read_timeout_seconds=REQUEST_TIMEOUT) as session,
            ):
                initialized = await session.initialize()
                self.assertEqual(initialized.serverInfo.name, SERVER_NAME)
                self.assertIsNotNone(initialized.capabilities.tools)

                tools = (await session.list_tools()).tools
                self.assertEqual([tool.name for tool in tools], [TOOL_NAME])
                schema = tools[0].inputSchema
                self.assertEqual(schema["type"], "object")
                self.assertCountEqual(schema["required"], ["left", "right"])
                self.assertCountEqual(schema["properties"], ["left", "right"])
                for parameter in ("left", "right"):
                    self.assertEqual(schema["properties"][parameter]["type"], "string")

                output = tools[0].outputSchema
                self.assertIsNotNone(output)
                self.assertEqual(output["type"], "object")
                self.assertEqual(output["required"], ["comparison"])
                self.assertEqual(output["properties"]["comparison"]["type"], "integer")
                self.assertEqual(output["properties"]["comparison"]["enum"], [-1, 0, 1])

                for left, right, expected in (
                    ("0.35", "0.4", -1), ("0.4", "0.40", 0), ("0.4", "0.35", 1)
                ):
                    with self.subTest(left=left, right=right):
                        result = await session.call_tool(TOOL_NAME, {"left": left, "right": right})
                        self.assertFalse(result.isError)
                        self.assertEqual(result.structuredContent, {"comparison": expected})

                for arguments, error_detail in (
                    ({"left": "1e2", "right": "0.4"}, "left must be a non-negative"),
                    ({"left": "0.4", "right": "-1"}, "right must be a non-negative"),
                    ({"left": 0.35, "right": "0.4"}, "Input should be a valid string"),
                    ({"left": "0.35", "right": True}, "Input should be a valid string"),
                    ({"left": None, "right": "0.4"}, "Input should be a valid string"),
                    ({"left": "0.35"}, "Field required"),
                    ({"right": "0.4"}, "Field required"),
                ):
                    with self.subTest(arguments=arguments):
                        result = await session.call_tool(TOOL_NAME, arguments)
                        self.assertTrue(result.isError)
                        self.assertIsNone(result.structuredContent)
                        self.assertTrue(result.content)
                        error = result.content[0]
                        self.assertIsInstance(error, TextContent)
                        self.assertIn(error_detail, error.text)

                recovered = await session.call_tool(TOOL_NAME, {"left": "2", "right": "10"})
                self.assertFalse(recovered.isError)
                self.assertEqual(recovered.structuredContent, {"comparison": -1})

    async def test_stdio_shutdown_returns_from_server_entry_point(self):
        # Record normal return outside stdout so a forced kill cannot pass this test.
        with TemporaryDirectory() as directory:
            marker = Path(directory) / "server-exited"
            launch = (
                "import runpy, sys; from pathlib import Path; "
                "runpy.run_module(sys.argv[1], run_name='__main__', alter_sys=True); "
                "Path(sys.argv[2]).write_text('returned', encoding='utf-8')"
            )
            params = StdioServerParameters(
                command=sys.executable,
                args=["-B", "-c", launch, SERVER_MODULE, str(marker)],
                cwd=REPO_ROOT,
            )
            with fail_after(SESSION_TIMEOUT):
                async with (
                    stdio_client(params) as streams,
                    ClientSession(*streams, read_timeout_seconds=REQUEST_TIMEOUT) as session,
                ):
                    initialized = await session.initialize()
                    self.assertEqual(initialized.serverInfo.name, SERVER_NAME)
                    self.assertFalse(marker.exists())

            self.assertTrue(marker.is_file(), "Server did not return after stdio closed")
            self.assertEqual(marker.read_text(encoding="utf-8"), "returned")
