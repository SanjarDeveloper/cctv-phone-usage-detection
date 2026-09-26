"""deploy/release/config_patch.py edits ONLY the assistant section (synthetic config)."""
import importlib.util
import pathlib

spec = importlib.util.spec_from_file_location(
    "config_patch", pathlib.Path(__file__).parents[1] / "deploy" / "release" / "config_patch.py")
CP = importlib.util.module_from_spec(spec)
spec.loader.exec_module(CP)

CFG = """judge:
  mode: "vlm"                  # detection setting with the same key and indent
  timeout_s: 5

assistant:
  enabled: true
  provider:
    name: local_llama
    model: "qwen3.5-2b-q8_0"
    timeout_s: 20
    # timeout_s: 15
  turn_deadline_s: 60           # whole turn
  narrate: "model"              # typed-claim replies (REPORTING.md §11.8)

analytics:
  turn_deadline_s: 7
"""


def test_agent_patch_touches_only_the_assistant_section():
    out = CP.patch(CFG, "qwen35-4b", "model", "agent")
    judge, rest = out.split("assistant:", 1)
    assistant, analytics = rest.split("analytics:", 1)
    assert judge == CFG.split("assistant:", 1)[0]
    assert analytics == CFG.split("analytics:", 1)[1]
    assert 'model: "qwen3.5-4b-q4_k_m"' in assistant and "    timeout_s: 45" in assistant
    assert "turn_deadline_s: 120" in assistant and 'mode: "agent"' in assistant
    assert "# timeout_s: 15" in assistant


def test_standard_patch_is_idempotent_and_reversible():
    agent = CP.patch(CFG, "qwen35-4b", "model", "agent")
    back = CP.patch(agent, "qwen35-2b", "model", "standard")
    assert 'mode: "standard"' in back and "    timeout_s: 20" in back and 'model: "qwen3.5-2b-q8_0"' in back
    assert CP.patch(CFG, "qwen35-2b") == CFG


def test_general_answers_is_written_explicitly():
    out = CP.patch(CFG, "qwen35-4b", "template", "agent", "false")
    assistant = out.split("assistant:", 1)[1].split("analytics:", 1)[0]
    assert "  general_answers: false" in assistant and 'narrate: "template"' in assistant
    assert CP.patch(out, "qwen35-4b", "template", "agent", "false") == out          # idempotent
    assert out.split("assistant:", 1)[0] == CFG.split("assistant:", 1)[0]             # judge section untouched
