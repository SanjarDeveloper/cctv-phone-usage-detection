"""Patch ONLY the assistant section of a production config.yaml.

    python3 config_patch.py <config.yaml> [--model qwen35-2b|qwen35-4b|qwen3-1.7b] [--narrate false|template|model]
                            [--mode agent|standard] [--general true|false] [--check]

Line-level edits (comments and every other section are preserved byte for byte); each edit must match
exactly once or nothing is written. Sets the provider model label and assistant.narrate
(default "model": typed-claim replies, REPORTING.md §11.8).
"""
import re
import sys

MODELS = {"qwen35-2b": "qwen3.5-2b-q8_0", "qwen3-1.7b": "qwen3-1.7b-q8_0", "qwen35-4b": "qwen3.5-4b-q4_k_m"}
# agent mode: several model rounds per turn and a larger model -> longer per-call timeout and turn deadline
MODE_TIMING = {"agent": (45, 120), "standard": (20, 60)}


def _set(out: str, rx: str, line: str, after_rx: str | None = None) -> str:
    n = len(re.findall(rx, out))
    if n == 1:
        return re.sub(rx + ".*$", lambda m: line, out, flags=re.M)
    if n == 0 and after_rx:
        return re.sub(after_rx, lambda m: m.group(1) + "\n" + line, out, count=1, flags=re.M)
    raise SystemExit(f"expected exactly one line for {rx!r}, found {n}")


def patch(text: str, model: str, narrate: str = "model", mode: str | None = None, general: str | None = None) -> str:
    # every edit is confined to the top-level `assistant:` block: other sections reuse keys at the same indent
    # (judge `  mode: "vlm"` is a DETECTION setting - caught by the dry run on egox, 2026-09-25)
    m = re.search(r"(?m)^assistant:\n(?:(?:[ \t].*|[ \t]*)\n)*", text)
    if not m:
        raise SystemExit("no top-level assistant: section")
    return text[:m.start()] + _patch_block(m.group(0), model, narrate, mode, general) + text[m.end():]


def _patch_block(out: str, model: str, narrate: str, mode: str | None, general: str | None = None) -> str:
    if mode:
        tmo, dl = MODE_TIMING[mode]
        out = _set(out, r"(?m)^    timeout_s: ", f"    timeout_s: {tmo}", after_rx=r'(^    model: "qwen.*)$')
        out = _set(out, r"(?m)^  turn_deadline_s: ",
                   f"  turn_deadline_s: {dl}".ljust(32) + "# whole turn: understanding + reports + narration",
                   after_rx=r"(^  narrate: .*)$")
        out = _set(out, r"(?m)^  mode: ", f'  mode: "{mode}"'.ljust(32) + "# agent = tool calling (REPORTING.md §11.10)",
                   after_rx=r"(^  narrate: .*)$")
    n = len(re.findall(r'(?m)^    model: "qwen[^"]*"', out))
    if n != 1:
        raise SystemExit(f"expected exactly one assistant.provider model line, found {n}")
    out = re.sub(r'(?m)^(    model: )"qwen[^"]*"', rf'\1"{MODELS[model]}"', out)
    value = "false" if narrate == "false" else f'"{narrate}"'
    line = f"  narrate: {value}".ljust(32) + "# typed-claim replies (REPORTING.md §11.8)"
    n = len(re.findall(r"(?m)^  narrate: ", out))
    if n == 1:
        out = re.sub(r"(?m)^  narrate: .*$", lambda m: line, out)
    elif n == 0:
        out = re.sub(r"(?m)^(  report_workers: \d+.*)$", lambda m: m.group(1) + "\n" + line, out, count=1)
    else:
        raise SystemExit("several narrate lines")
    if general is not None:
        # the scope policy is EXPLICIT in production config, never an implicit code default (REPORTING.md §11.10)
        out = _set(out, r"(?m)^  general_answers: ", f"  general_answers: {general}".ljust(32)
                   + "# false: unrelated requests get a short decline", after_rx=r"(^  narrate: .*)$")
    return out


if __name__ == "__main__":
    path = sys.argv[1]
    arg = lambda k, d: sys.argv[sys.argv.index(k) + 1] if k in sys.argv else d      # noqa: E731
    src = open(path, encoding="utf-8").read()
    gen = arg("--general", None)
    if gen not in (None, "true", "false"):
        raise SystemExit("--general must be true or false")
    new = patch(src, arg("--model", "qwen35-2b"), arg("--narrate", "model"), arg("--mode", None), gen)
    import difflib
    changed = [x for x in difflib.unified_diff(src.splitlines(), new.splitlines(), lineterm="", n=0)
               if x[:1] in "+-" and not x.startswith(("+++", "---"))]
    if "--check" in sys.argv:
        print("\n".join(changed) or "no change")
        sys.exit(0)
    open(path, "w", encoding="utf-8", newline="\n").write(new)
    print(f"patched {len(changed)} line(s)")
