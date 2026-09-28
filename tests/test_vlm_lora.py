"""The LoRA verifier service must parse answers exactly like the kestrel service it replaces."""
import ast
import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[1] / "vlm"


def _fn(path):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    ns = {}
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == "parse_verdict" or \
                isinstance(node, ast.Assign) and any(getattr(t, "id", "") == "UNSURE" for t in node.targets):
            exec(compile(ast.Module([node], []), str(path), "exec"), ns)
    return ns["parse_verdict"]


def test_parse_verdict_identical():
    a, b = _fn(ROOT / "vlm_service.py"), _fn(ROOT / "vlm_service_lora.py")
    for s in ["yes", "Yes.", "no", "No", " no.", "not sure", "unknown", "maybe", "using a phone", "typing", "", "'yes'",
              "YES, holding a phone", "No, typing on a laptop", "can't tell", "uncertain"]:
        assert a(s) == b(s), s
