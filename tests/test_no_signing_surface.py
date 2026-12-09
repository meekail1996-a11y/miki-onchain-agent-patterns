"""Static proof that the agent has no signing or broadcasting surface.

The check walks the real `agent/` tree with `ast`, so prose in a docstring or a
comment cannot trigger it, while a newly added call cannot hide from it. The
scanner is also exercised against known-bad snippets, so a scanner that silently
stopped detecting anything fails the suite instead of passing it.
"""

import ast
import re
import unittest
from pathlib import Path

AGENT_ROOT = Path(__file__).resolve().parents[1] / "agent"

# Attribute or bare names that exist only to sign, or to submit a transaction.
FORBIDDEN_NAMES = frozenset(
    {
        "send_transaction",
        "send_raw_transaction",
        "send_signed_transaction",
        "sign_transaction",
        "sign_typed_data",
        "sign",
        "transact",
        "from_key",
    }
)

FORBIDDEN_MODULES = frozenset({"eth_account", "eth_keys", "eth_keyfile"})

SECRET_NAME_HINTS = (
    "private_key",
    "privatekey",
    "secret_key",
    "mnemonic",
    "seed_phrase",
    "signing_key",
    "keystore",
)

PRIVATE_KEY_LITERAL = re.compile(r"^(0x)?[0-9a-fA-F]{64}$")


def _docstrings(tree):
    """Ids of the string constants that are documentation, not code."""

    keep = set()

    for node in ast.walk(tree):
        if not isinstance(
            node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
        ):
            continue

        body = getattr(node, "body", [])

        if not body:
            continue

        first = body[0]

        if (
            isinstance(first, ast.Expr)
            and isinstance(first.value, ast.Constant)
            and isinstance(first.value.value, str)
        ):
            keep.add(id(first.value))

    return keep


def _is_secret_name(name):
    lowered = name.lower()
    return any(hint in lowered for hint in SECRET_NAME_HINTS)


def scan_source(source, filename="<memory>"):
    """Return [(line, reason)] for every signing or key-material pattern."""

    tree = ast.parse(source, filename=filename)
    docstrings = _docstrings(tree)
    problems = []

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.split(".")[0] in FORBIDDEN_MODULES:
                    problems.append((node.lineno, f"imports {alias.name}"))
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""

            if module.split(".")[0] in FORBIDDEN_MODULES:
                problems.append((node.lineno, f"imports from {module}"))
        elif isinstance(node, ast.Attribute):
            if node.attr in FORBIDDEN_NAMES:
                problems.append((node.lineno, f"calls .{node.attr}"))
            elif _is_secret_name(node.attr):
                problems.append((node.lineno, f"reads key material {node.attr}"))
        elif isinstance(node, ast.Name):
            if node.id in FORBIDDEN_NAMES:
                problems.append((node.lineno, f"references {node.id}"))
            elif node.id in FORBIDDEN_MODULES:
                problems.append((node.lineno, f"references module {node.id}"))
            elif _is_secret_name(node.id):
                problems.append((node.lineno, f"references key material {node.id}"))
        elif isinstance(node, ast.arg):
            if _is_secret_name(node.arg):
                problems.append((node.lineno, f"parameter {node.arg}"))
        elif isinstance(node, ast.keyword):
            if node.arg and _is_secret_name(node.arg):
                problems.append((node.lineno, f"keyword {node.arg}"))
        elif isinstance(node, ast.Constant):
            value = node.value

            if not isinstance(value, str) or id(node) in docstrings:
                continue

            text = value.strip()

            if PRIVATE_KEY_LITERAL.match(text):
                problems.append((node.lineno, "private-key-like literal"))
            elif "\n" not in text and len(text) < 40 and _is_secret_name(text):
                problems.append((node.lineno, f"key-material name {text!r}"))

    return problems


def scan_tree(root=AGENT_ROOT):
    """Return ['path:line: reason'] for every Python file under `root`."""

    problems = []

    for path in sorted(Path(root).rglob("*.py")):
        source = path.read_text(encoding="utf-8")

        for lineno, reason in scan_source(source, str(path)):
            problems.append(f"{path}:{lineno}: {reason}")

    return problems


KEY_MATERIAL_REASONS = (
    "key material",
    "key-material name",
    "private-key-like literal",
    "parameter ",
    "keyword ",
)


class TestAgentSourceIsReadOnly(unittest.TestCase):
    def test_no_signing_or_broadcasting_surface(self):
        problems = scan_tree()

        self.assertEqual(
            problems,
            [],
            "signing or broadcasting surface found in agent/:\n"
            + "\n".join(problems),
        )

    def test_no_key_material_names_or_literals(self):
        problems = [
            entry
            for entry in scan_tree()
            if any(reason in entry for reason in KEY_MATERIAL_REASONS)
        ]

        self.assertEqual(
            problems,
            [],
            "private-key material referenced in agent/:\n" + "\n".join(problems),
        )


class TestScannerDetectsKnownPatterns(unittest.TestCase):
    def test_every_signing_api_is_detected(self):
        for snippet in (
            "w3.eth.send_transaction({})",
            "w3.eth.send_raw_transaction(b'')",
            "acct.sign_transaction(tx)",
            "acct.sign_typed_data(payload)",
            "acct.sign(message)",
            "contract.functions.transfer(a, b).transact({})",
            "from eth_account import Account",
            "import eth_account",
            "import eth_account.account",
            "Account.from_key(key)",
        ):
            with self.subTest(snippet=snippet):
                self.assertTrue(scan_source(snippet), snippet)

    def test_every_key_material_pattern_is_detected(self):
        for snippet in (
            'KEY = "0x' + "a" * 64 + '"',
            'RAW = "' + "b" * 64 + '"',
            "private_key = load()",
            "def connect(private_key=None): pass",
            "build(private_key=value)",
            'wallet = {"mnemonic": words}',
            "signer = eth_keys",
        ):
            with self.subTest(snippet=snippet):
                self.assertTrue(scan_source(snippet), snippet)


class TestScannerIgnoresDocumentation(unittest.TestCase):
    def test_prose_in_docstrings_and_comments_is_not_flagged(self):
        source = (
            '"""This module never calls send_transaction or sign_transaction."""\n'
            "# send_raw_transaction is deliberately absent.\n"
            "VALUE = 1\n"
        )

        self.assertEqual(scan_source(source), [])

    def test_a_hex_string_in_a_docstring_is_not_a_key_literal(self):
        source = (
            '"""An example fake key 0x' + "a" * 64 + ' is not a real key."""\n'
            "X = 1\n"
        )

        self.assertEqual(scan_source(source), [])

    def test_an_api_mentioned_in_a_function_docstring_is_ignored(self):
        source = (
            "def f():\n"
            '    """Never call eth_account.Account.from_key here."""\n'
            "    return 1\n"
        )

        self.assertEqual(scan_source(source), [])


if __name__ == "__main__":
    unittest.main()
