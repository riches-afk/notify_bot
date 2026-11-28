from unittest import TestCase

from tests.architecture.import_rules import CLI_MODULE_LAYERS, PROJECT_LAYERS, check_imports


class ControllerBoundaries(TestCase):
    def test_rejects_import_when_prompt_toolkit_escapes_infrastructure(self) -> None:
        """Given every other layer; When importing terminal APIs; Then reject each edge."""
        modules = (
            *(f"{layer}.ctrl_policy" for layer in PROJECT_LAYERS
              if layer not in {"infrastructure", "bootstrap", "cli"}),
            "bootstrap", *CLI_MODULE_LAYERS,
        )
        statements = (
            ("import prompt_toolkit as terminal", ("prompt_toolkit",)),
            ("import prompt_toolkit.completion as completion", ("prompt_toolkit.completion",)),
            ("from prompt_toolkit import PromptSession as session, print_formatted_text as render",
             ("prompt_toolkit.PromptSession", "prompt_toolkit.print_formatted_text")),
            ("from prompt_toolkit.history import History as history",
             ("prompt_toolkit.history.History",)),
            ("from prompt_toolkit import *", ("prompt_toolkit",)),
        )
        for module in modules:
            for statement, dependencies in statements:
                for line, source in (
                    (1, statement),
                    (2, f"def inspect():\n    {statement}"),
                    (2, f"if TYPE_CHECKING:\n    {statement}"),
                    (3, f"def inspect():\n    if TYPE_CHECKING:\n        {statement}"),
                ):
                    with self.subTest(module=module, source=source):
                        violations = check_imports(source, f"relay_engine.{module}")

                        self.assertEqual(violations, tuple(
                            f"relay_engine.{module}:{line}: forbidden import {dependency}"
                            for dependency in dependencies
                        ))

    def test_accepts_import_when_infrastructure_owns_prompt_toolkit_adapters(self) -> None:
        """Given the terminal adapter; When importing toolkit APIs lazily; Then allow them."""
        for statement in (
            "import prompt_toolkit as terminal",
            "import prompt_toolkit.completion as completion",
            "from prompt_toolkit import PromptSession, print_formatted_text",
            "from prompt_toolkit.history import History",
            "from prompt_toolkit import *",
        ):
            for source in (statement, f"def prompt():\n    {statement}",
                           f"if TYPE_CHECKING:\n    {statement}"):
                with self.subTest(source=source):
                    violations = check_imports(source, "relay_engine.infrastructure.ctrl_terminal")

                    self.assertEqual(violations, ())
