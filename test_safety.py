"""Issue #70: the external-write and send switches fail closed, and no code writes to an
outside system without checking them."""
import ast
import os
import pathlib
import unittest
from unittest.mock import patch

import safety

ROOT = pathlib.Path(__file__).resolve().parent
# What this scan is (Issue #77): supplementary detection. The guarantee is outbound.write(), which
# refuses at runtime unless APP_EXTERNAL_WRITES_ENABLED is exactly "true". This scan flags code that
# writes to an outside system without that check, so it can't slip in unnoticed. It follows import
# aliases, generic request methods and nested modules, but static analysis can't see every dynamic
# call (getattr, eval, a client passed in from elsewhere), so it is a net, not a proof.
WRITE_METHODS = {"post", "put", "patch", "delete"}
READ_METHODS = {"GET", "HEAD", "OPTIONS"}
HTTP_MODULES = {"requests", "httpx", "urllib3", "aiohttp", "http", "urllib"}
# Names commonly used for client objects (self.session, http, ...), whatever they were built from.
HTTP_CLIENTS = {"session", "http", "client"}
# Slack post name is split so test_eod_report's "no Slack send anywhere" scan stays strict.
WRITE_APIS = {"batchUpdate", "chat_" + "postMessage", "chat_update", "files_upload", "send_message"}
# Only the exact opt-in check guards a write. send_simulation_only() is True by default, so it
# can never be the condition that lets a write run.
WRITE_GUARD = "external_writes_enabled"
SKIP_DIRS = {".git", ".venv", "venv", "env", "node_modules", "site-packages", "private", "__pycache__"}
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
    if func is None:
        return False  # a write at module level runs on import: never guarded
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


def _root(node):
    while isinstance(node, (ast.Attribute, ast.Call)):
        node = node.value if isinstance(node, ast.Attribute) else node.func
    return node.id if isinstance(node, ast.Name) else ""


def _http_names(tree):
    """Names bound to an HTTP library in this file: modules (`import requests as r`), functions
    (`from requests import post as p`) and client objects (`s = r.Session()`)."""
    modules, functions = set(), {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.split(".")[0] in HTTP_MODULES:
                    modules.add((alias.asname or alias.name).split(".")[0])
        elif isinstance(node, ast.ImportFrom) and (node.module or "").split(".")[0] in HTTP_MODULES:
            for alias in node.names:
                functions[alias.asname or alias.name] = alias.name
    clients = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call) and \
                (_root(node.value) in modules or _root(node.value) in functions):
            clients |= {t.id for t in node.targets if isinstance(t, ast.Name)}
    return modules, functions, clients


def _method_arg(call):
    """The HTTP method of a generic request(...) call, or None when it is not a literal."""
    arg = call.args[0] if call.args else next((k.value for k in call.keywords if k.arg == "method"), None)
    return arg.value.upper() if isinstance(arg, ast.Constant) and isinstance(arg.value, str) else None


def _write_name(call, modules, functions, clients):
    """A short name for the write this call makes, or "" when it is not an outside write."""
    func = call.func
    if isinstance(func, ast.Name):
        real = functions.get(func.id)
        if real in WRITE_METHODS:
            return func.id
        if real in {"request", "urlopen"} and (real == "urlopen" or _method_arg(call) not in READ_METHODS):
            return func.id
        return ""
    if not isinstance(func, ast.Attribute):
        return ""
    attr, owner = func.attr, func.value
    if attr in WRITE_APIS:
        return f"{_root(owner) or '?'}.{attr}"
    root = _root(owner)
    owner_name = owner.id if isinstance(owner, ast.Name) else getattr(owner, "attr", "")
    http = root in modules or root in clients or owner_name in HTTP_CLIENTS or root in functions
    if not http:
        return ""
    if attr in WRITE_METHODS:
        return f"{owner_name}.{attr}"
    if attr in {"request", "urlopen"} and (attr == "urlopen" or _method_arg(call) not in READ_METHODS):
        return f"{owner_name}.{attr}"
    return ""


def _python_files(root):
    for path in sorted(root.rglob("*.py")):
        rel = path.relative_to(root)
        if path.name.startswith("test_") or SKIP_DIRS & set(rel.parts[:-1]):
            continue
        yield rel.as_posix(), path


def unguarded_write_calls(root=ROOT):
    found = []
    for rel, path in _python_files(root):
        tree = ast.parse(path.read_text(), filename=rel)
        parents = {child: parent for parent in ast.walk(tree) for child in ast.iter_child_nodes(parent)}
        modules, functions, clients = _http_names(tree)
        for call in [n for n in ast.walk(tree) if isinstance(n, ast.Call)]:
            name = _write_name(call, modules, functions, clients)
            if not name:
                continue
            func = parents.get(call)
            while func is not None and not isinstance(func, (ast.FunctionDef, ast.AsyncFunctionDef)):
                func = parents.get(func)
            where = func.name if func else "<module>"
            if (rel, where) not in READ_ONLY_POSTS and not _controlled(call, func, parents):
                found.append(f"{rel}:{call.lineno} {where}() calls {name}")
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

    def test_scan_follows_aliases_generic_requests_and_subpackages(self):
        """Issue #77: writes hidden behind an alias, a generic request method or a nested module."""
        import tempfile
        files = {
            "alias.py": "import requests as r\ndef push():\n    r.post('https://example.invalid')\n",
            "fromimport.py": "from requests import put as send\ndef push():\n    send('https://example.invalid')\n",
            "generic.py": "import requests\ndef push():\n    requests.request('POST', 'https://example.invalid')\n",
            "anymethod.py": "import requests\ndef push(m):\n    requests.request(method=m, url='https://example.invalid')\n",
            "sessionvar.py": "import httpx\ndef push():\n    c = httpx.Client()\n    c.patch('https://example.invalid')\n",
            "urllibpost.py": "from urllib.request import urlopen\ndef push():\n    urlopen('https://example.invalid', data=b'x')\n",
            "atimport.py": "import requests\nrequests.delete('https://example.invalid')\n",
            "pkg/writer.py": "import requests\ndef push():\n    requests.post('https://example.invalid')\n",
            "readget.py": "import requests as r\ndef read():\n    r.request('GET', 'https://example.invalid')\n    r.get('https://example.invalid')\n",
            "guardedalias.py": "import requests as r, safety\ndef push():\n    if not safety.external_writes_enabled():\n"
                               "        raise RuntimeError\n    r.request('POST', 'https://example.invalid')\n",
        }
        with tempfile.TemporaryDirectory() as tmp:
            for name, text in files.items():
                path = pathlib.Path(tmp, name)
                path.parent.mkdir(exist_ok=True)
                path.write_text(text)
            self.assertEqual(unguarded_write_calls(pathlib.Path(tmp)), [
                "alias.py:3 push() calls r.post",
                "anymethod.py:3 push() calls requests.request",
                "atimport.py:2 <module>() calls requests.delete",
                "fromimport.py:3 push() calls send",
                "generic.py:3 push() calls requests.request",
                "pkg/writer.py:3 push() calls requests.post",
                "sessionvar.py:4 push() calls c.patch",
                "urllibpost.py:3 push() calls urlopen",
            ])


class OutboundBoundaryTests(unittest.TestCase):
    """Issue #77: the one runtime gate for outside writes fails closed."""
    def test_refuses_unless_exactly_true(self):
        import outbound
        for value in (None, "", "false", "TRUE", "True", "true ", "1", "yes"):
            env = {} if value is None else {"APP_EXTERNAL_WRITES_ENABLED": value}
            with patch.dict(os.environ, env, clear=True), patch("outbound.requests.request") as send:
                with self.assertRaises(outbound.ExternalWritesDisabled):
                    outbound.write("POST", "https://example.invalid", json={})
                send.assert_not_called()

    def test_sends_only_when_switched_on(self):
        import outbound
        with patch.dict(os.environ, {"APP_EXTERNAL_WRITES_ENABLED": "true"}, clear=True), \
                patch("outbound.requests.request") as send:
            outbound.write("POST", "https://example.invalid", json={"a": 1})
        send.assert_called_once_with("POST", "https://example.invalid", json={"a": 1})


class ReadOnlyAllowlistTests(unittest.TestCase):
    def test_read_only_allowlist_still_exists(self):
        """If an allowlisted function is renamed, the allowlist must be reviewed, not silently widened."""
        for file, func in READ_ONLY_POSTS:
            tree = ast.parse((ROOT / file).read_text())
            self.assertIn(func, {n.name for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)})


if __name__ == "__main__":
    unittest.main()
