"""Issue #70: the external-write and send switches fail closed, and no code writes to an
outside system without checking them."""
import ast
import os
import pathlib
import unittest
from unittest.mock import patch

import safety

ROOT = pathlib.Path(__file__).resolve().parent
# Calls that change data in another system. Reads (GET) are not listed.
WRITE_METHODS = {"post", "put", "patch", "delete"}
HTTP_CLIENTS = {"requests", "session", "http", "httpx", "urllib3"}
# Slack post name is split so test_eod_report's "no Slack send anywhere" scan stays strict.
WRITE_APIS = {"batchUpdate", "chat_" + "postMessage", "chat_update", "files_upload", "send_message"}
# Only the exact opt-in check guards a write. send_simulation_only() is True by default, so it
# can never be the condition that lets a write run.
WRITE_GUARD = "external_writes_enabled"
# Known calls that use POST but only read, each with the reason.
READ_ONLY_POSTS = {
    ("shopify_source.py", "_access_token"): "OAuth token exchange; grants no write scope (write scopes are refused)",
    ("shopify_source.py", "_graphql_once"): "Allowlisted read queries only; mutations refused before sending",
}


def _is_guard_call(node):
    return isinstance(node, ast.Call) and not node.args and not node.keywords and \
        (getattr(node.func, "attr", None) or getattr(node.func, "id", None)) == WRITE_GUARD


def _enables(test):
    """True when the test can only be true if writes are enabled: the guard call itself, or an
    `and` chain that includes it. `or`, comparisons and anything else are not accepted."""
    if _is_guard_call(test):
        return True
    return isinstance(test, ast.BoolOp) and isinstance(test.op, ast.And) and any(_is_guard_call(v) for v in test.values)


def _is_negated_guard(test):
    return isinstance(test, ast.UnaryOp) and isinstance(test.op, ast.Not) and _is_guard_call(test.operand)


def _exits(body):
    return bool(body) and isinstance(body[-1], (ast.Return, ast.Raise))


def _controlled(call, func, parents):
    """True only when the guard's result decides whether this write runs:
    inside `if guard(): ...` (not its else branch), or after an early `if not guard(): return/raise`
    placed before the write at the top level of the function."""
    child, node = call, parents.get(call)
    while node is not None and node is not func:
        if isinstance(node, ast.If) and child in node.body and _enables(node.test):
            return True
        child, node = node, parents.get(node)
    top = child  # the top-level statement of the function that contains the write
    for stmt in func.body:
        if stmt is top:
            break
        if isinstance(stmt, ast.If) and _is_negated_guard(stmt.test) and _exits(stmt.body):
            return True
    return False


def unguarded_write_calls(root=ROOT):
    found = []
    for path in sorted(root.glob("*.py")):
        if path.name.startswith("test_"):
            continue
        tree = ast.parse(path.read_text(), filename=path.name)
        parents = {child: parent for parent in ast.walk(tree) for child in ast.iter_child_nodes(parent)}
        for func in [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]:
            for call in [n for n in ast.walk(func) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)]:
                attr, owner = call.func.attr, call.func.value
                owner_name = owner.id if isinstance(owner, ast.Name) else getattr(owner, "attr", "")
                is_write = (attr in WRITE_METHODS and owner_name in HTTP_CLIENTS) or attr in WRITE_APIS
                if is_write and (path.name, func.name) not in READ_ONLY_POSTS and not _controlled(call, func, parents):
                    found.append(f"{path.name}:{call.lineno} {func.name}() calls {owner_name}.{attr}")
    return found


class SwitchTests(unittest.TestCase):
    def test_external_writes_off_unless_exactly_true(self):
        for value in (None, "", "false", "TRUE", "True", "true ", " true", "1", "yes"):
            env = {} if value is None else {"APP_EXTERNAL_WRITES_ENABLED": value}
            with patch.dict(os.environ, env, clear=True):
                self.assertFalse(safety.external_writes_enabled(), repr(value))
        with patch.dict(os.environ, {"APP_EXTERNAL_WRITES_ENABLED": "true"}, clear=True):
            self.assertTrue(safety.external_writes_enabled())

    def test_send_simulation_on_unless_exactly_false(self):
        for value in (None, "", "true", "False", "FALSE", "false ", "0", "no"):
            env = {} if value is None else {"REPORT_SEND_SIMULATION_ONLY": value}
            with patch.dict(os.environ, env, clear=True):
                self.assertTrue(safety.send_simulation_only(), repr(value))
        with patch.dict(os.environ, {"REPORT_SEND_SIMULATION_ONLY": "false"}, clear=True):
            self.assertFalse(safety.send_simulation_only())


class WriteCallScanTests(unittest.TestCase):
    def test_no_unguarded_external_writes(self):
        self.assertEqual(unguarded_write_calls(), [])

    def test_scan_catches_an_unguarded_write(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            pathlib.Path(tmp, "bad.py").write_text(
                "import requests\ndef push():\n    requests.post('https://example.invalid', json={})\n")
            pathlib.Path(tmp, "ok.py").write_text(
                "import requests, safety\ndef push():\n    if safety.external_writes_enabled():\n"
                "        requests.post('https://example.invalid', json={})\n")
            pathlib.Path(tmp, "early.py").write_text(
                "import requests, safety\ndef push():\n    if not safety.external_writes_enabled():\n"
                "        return\n    requests.post('https://example.invalid')\n")
            pathlib.Path(tmp, "ignored.py").write_text(
                "import requests, safety\ndef push():\n    safety.external_writes_enabled()\n"
                "    requests.post('https://example.invalid')\n")
            pathlib.Path(tmp, "after.py").write_text(
                "import requests, safety\ndef push():\n    requests.post('https://example.invalid')\n"
                "    if not safety.external_writes_enabled():\n        return\n")
            pathlib.Path(tmp, "elsebranch.py").write_text(
                "import requests, safety\ndef push():\n    if safety.external_writes_enabled():\n        pass\n"
                "    else:\n        requests.post('https://example.invalid')\n")
            pathlib.Path(tmp, "simulation.py").write_text(
                "import requests, safety\ndef push():\n    if safety.send_simulation_only():\n"
                "        requests.post('https://example.invalid')\n")
            pathlib.Path(tmp, "ortrue.py").write_text(
                "import requests, safety\ndef push():\n    if safety.external_writes_enabled() or True:\n"
                "        requests.post('https://example.invalid')\n")
            pathlib.Path(tmp, "andok.py").write_text(
                "import requests, safety\ndef push(x):\n    if x and safety.external_writes_enabled():\n"
                "        requests.post('https://example.invalid')\n")
            self.assertEqual(unguarded_write_calls(pathlib.Path(tmp)), [
                "after.py:3 push() calls requests.post",
                "bad.py:3 push() calls requests.post",
                "elsebranch.py:6 push() calls requests.post",
                "ignored.py:4 push() calls requests.post",
                "ortrue.py:4 push() calls requests.post",
                "simulation.py:4 push() calls requests.post",
            ])

    def test_read_only_allowlist_still_exists(self):
        """If an allowlisted function is renamed, the allowlist must be reviewed, not silently widened."""
        for file, func in READ_ONLY_POSTS:
            tree = ast.parse((ROOT / file).read_text())
            self.assertIn(func, {n.name for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)})


if __name__ == "__main__":
    unittest.main()
