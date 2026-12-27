import sys
import unittest
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

from anyio import fail_after
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.types import TextContent, Tool


REPO_ROOT = Path(__file__).resolve().parents[2]
SERVER_MODULE = "backend.math_mcp.server"
SERVER_NAME = "WonderPals Math MCP Server"
TOOL_NAME = "compare_decimal"
EQUIVALENT_TOOL_NAME = "equivalent_decimal"
METRICS_TOOL_NAME = "rectangle_metrics"
FROM_PERIMETER_TOOL_NAME = "rectangle_from_perimeter"
COUNTEREXAMPLE_TOOL_NAME = "verify_same_perimeter_counterexample"
RECTANGLE_INPUTS = {
    METRICS_TOOL_NAME: ("length", "width"),
    FROM_PERIMETER_TOOL_NAME: ("length", "perimeter"),
    COUNTEREXAMPLE_TOOL_NAME: (
        "first_length", "first_width", "second_length", "second_width", "target_perimeter"
    ),
}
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
                self.assertCountEqual(
                    [tool.name for tool in tools], [TOOL_NAME, EQUIVALENT_TOOL_NAME, *RECTANGLE_INPUTS]
                )
                tools_by_name = {tool.name: tool for tool in tools}
                for name in (TOOL_NAME, EQUIVALENT_TOOL_NAME):
                    tool = tools_by_name[name]
                    with self.subTest(tool=tool.name):
                        schema = tool.inputSchema
                        self.assertEqual(schema["type"], "object")
                        self.assertCountEqual(schema["required"], ["left", "right"])
                        self.assertCountEqual(schema["properties"], ["left", "right"])
                        for parameter in ("left", "right"):
                            self.assertEqual(schema["properties"][parameter]["type"], "string")

                output = tools_by_name[TOOL_NAME].outputSchema
                self.assertIsNotNone(output)
                self.assertEqual(output["type"], "object")
                self.assertEqual(output["required"], ["comparison"])
                self.assertEqual(output["properties"]["comparison"]["type"], "integer")
                self.assertEqual(output["properties"]["comparison"]["enum"], [-1, 0, 1])

                equivalence_output = tools_by_name[EQUIVALENT_TOOL_NAME].outputSchema
                self.assertIsNotNone(equivalence_output)
                self.assertEqual(equivalence_output["type"], "object")
                self.assertCountEqual(equivalence_output["required"], ["equivalent", "rule"])
                properties = equivalence_output["properties"]
                self.assertCountEqual(properties, ["equivalent", "rule"])
                self.assertEqual(properties["equivalent"]["type"], "boolean")
                self.assertEqual(properties["rule"]["type"], "string")
                self.assertCountEqual(
                    properties["rule"]["enum"],
                    ["trailing_zeros", "numeric_equivalence", "not_equivalent"],
                )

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

                for left, right, equivalent, rule in (
                    ("0.4", "0.40", True, "trailing_zeros"),
                    ("0.40", "0.4", True, "trailing_zeros"),
                    ("2", "2.000", True, "trailing_zeros"),
                    ("02.3", "2.30", True, "numeric_equivalence"),
                    ("02.3", "02.30", True, "trailing_zeros"),
                    ("2.3", "2.3", True, "numeric_equivalence"),
                    ("0.35", "0.4", False, "not_equivalent"),
                ):
                    with self.subTest(left=left, right=right, rule=rule):
                        result = await session.call_tool(
                            EQUIVALENT_TOOL_NAME, {"left": left, "right": right}
                        )
                        self.assertFalse(result.isError)
                        self.assertEqual(result.structuredContent, {"equivalent": equivalent, "rule": rule})

                for arguments in (
                    {"left": "1e2", "right": "0.4"},
                    {"left": 0.4, "right": "0.4"},
                    {"left": "0.4", "right": True},
                    {"left": "0.4", "right": None},
                    {"left": "0.4"},
                ):
                    with self.subTest(tool=EQUIVALENT_TOOL_NAME, arguments=arguments):
                        result = await session.call_tool(EQUIVALENT_TOOL_NAME, arguments)
                        self.assertTrue(result.isError)
                        self.assertIsNone(result.structuredContent)
                        self.assertTrue(result.content)

                self._assert_rectangle_schemas(tools_by_name)
                await self._exercise_rectangle_tools(session)

    def _assert_rectangle_schemas(self, tools: dict[str, Tool]) -> None:
        for name, parameters in RECTANGLE_INPUTS.items():
            with self.subTest(tool=name):
                schema = tools[name].inputSchema
                self.assertEqual(schema["type"], "object")
                self.assertCountEqual(schema["required"], parameters)
                self.assertCountEqual(schema["properties"], parameters)
                for parameter in parameters:
                    self.assertEqual(schema["properties"][parameter]["type"], "integer")
                    self.assertEqual(schema["properties"][parameter]["exclusiveMinimum"], 0)

        metrics = tools[METRICS_TOOL_NAME].outputSchema
        self.assertIsNotNone(metrics)
        self.assertEqual(tools[FROM_PERIMETER_TOOL_NAME].outputSchema, metrics)
        self.assertEqual(metrics["type"], "object")
        self.assertCountEqual(metrics["required"], ["length", "width", "perimeter", "area"])
        self.assertEqual({name: field["type"] for name, field in metrics["properties"].items()},
                         dict.fromkeys(("length", "width", "perimeter", "area"), "integer"))

        counter = tools[COUNTEREXAMPLE_TOOL_NAME].outputSchema
        self.assertIsNotNone(counter)
        self.assertEqual(counter["type"], "object")
        self.assertCountEqual(counter["required"], [
            "first", "second", "target_perimeter", "matches_target_perimeter",
            "areas_differ", "is_counterexample", "reason",
        ])
        fields = counter["properties"]
        for name in ("first", "second"):
            self.assertEqual(fields[name]["$ref"], "#/$defs/RectangleMetricsResult")
        self.assertEqual(counter["$defs"]["RectangleMetricsResult"], metrics)
        self.assertEqual(fields["target_perimeter"]["type"], "integer")
        for name in ("matches_target_perimeter", "areas_differ", "is_counterexample"):
            self.assertEqual(fields[name]["type"], "boolean")
        self.assertEqual(fields["reason"]["type"], "string")
        self.assertCountEqual(fields["reason"]["enum"], [
            "perimeter_mismatch", "equal_area", "different_areas",
        ])

    async def _exercise_rectangle_tools(self, session: ClientSession) -> None:
        t2 = {"first_length": 5, "first_width": 3, "second_length": 6,
              "second_width": 2, "target_perimeter": 16}
        for tool, arguments, expected in (
            (METRICS_TOOL_NAME, {"length": 3, "width": 5},
             {"length": 3, "width": 5, "perimeter": 16, "area": 15}),
            (FROM_PERIMETER_TOOL_NAME, {"length": 6, "perimeter": 20},
             {"length": 6, "width": 4, "perimeter": 20, "area": 24}),
            (FROM_PERIMETER_TOOL_NAME, {"length": 6, "perimeter": 24},
             {"length": 6, "width": 6, "perimeter": 24, "area": 36}),
            (COUNTEREXAMPLE_TOOL_NAME, t2, {
                "first": {"length": 5, "width": 3, "perimeter": 16, "area": 15},
                "second": {"length": 6, "width": 2, "perimeter": 16, "area": 12},
                "target_perimeter": 16, "matches_target_perimeter": True,
                "areas_differ": True, "is_counterexample": True, "reason": "different_areas",
            }),
        ):
            with self.subTest(tool=tool, arguments=arguments):
                result = await session.call_tool(tool, arguments)
                self.assertFalse(result.isError)
                self.assertEqual(result.structuredContent, expected)

        for arguments, matches, areas_differ, reason in (
            ({**t2, "second_length": 3, "second_width": 5}, True, False, "equal_area"),
            ({**t2, "second_width": 3}, False, True, "perimeter_mismatch"),
        ):
            with self.subTest(arguments=arguments):
                result = await session.call_tool(COUNTEREXAMPLE_TOOL_NAME, arguments)
                self.assertFalse(result.isError)
                outcome = result.structuredContent
                self.assertIsNotNone(outcome)
                self.assertIs(outcome["matches_target_perimeter"], matches)
                self.assertIs(outcome["areas_differ"], areas_differ)
                self.assertIs(outcome["is_counterexample"], False)
                self.assertEqual(outcome["reason"], reason)

        for tool, arguments, error_detail in (
            (METRICS_TOOL_NAME, {"length": True, "width": 3}, "valid integer"),
            (METRICS_TOOL_NAME, {"length": 5, "width": 3.0}, "valid integer"),
            (METRICS_TOOL_NAME, {"length": 5, "width": 0}, "greater than 0"),
            (FROM_PERIMETER_TOOL_NAME, {"length": 6, "perimeter": "20"}, "valid integer"),
            (FROM_PERIMETER_TOOL_NAME, {"length": 6, "perimeter": 21}, "must be even"),
            (FROM_PERIMETER_TOOL_NAME, {"length": 6, "perimeter": 12}, "greater than twice length"),
            (COUNTEREXAMPLE_TOOL_NAME, {**t2, "second_length": -1}, "greater than 0"),
            (COUNTEREXAMPLE_TOOL_NAME, {**t2, "target_perimeter": None}, "valid integer"),
        ):
            with self.subTest(tool=tool, arguments=arguments):
                result = await session.call_tool(tool, arguments)
                self.assertTrue(result.isError)
                self.assertIsNone(result.structuredContent)
                self.assertTrue(result.content)
                error = result.content[0]
                self.assertIsInstance(error, TextContent)
                self.assertIn(error_detail, error.text)

        recovered = await session.call_tool(METRICS_TOOL_NAME, {"length": 4, "width": 4})
        self.assertFalse(recovered.isError)
        self.assertEqual(recovered.structuredContent, {
            "length": 4, "width": 4, "perimeter": 16, "area": 16,
        })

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
