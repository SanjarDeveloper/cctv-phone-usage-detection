"""Patch ONLY the assistant section of a production config.yaml for the Qwen3.5-2B release.

    python3 config_patch.py <config.yaml> [--model qwen35-2b|qwen3-1.7b] [--check]

Line-level edits (comments and every other section are preserved byte for byte); each edit must match
exactly once or nothing is written. Sets: provider model label, narrate: false, prompt fields untouched.
"""
import re
import sys

MODELS = {"qwen35-2b": "qwen3.5-2b-q8_0", "qwen3-1.7b": "qwen3-1.7b-q8_0"}


def patch(text: str, model: str) -> str:
    out = text
    n = len(re.findall(r'(?m)^    model: "qwen[^"]*"', out))
    if n != 1:
        raise SystemExit(f"expected exactly one assistant.provider model line, found {n}")
    out = re.sub(r'(?m)^(    model: )"qwen[^"]*"', rf'\1"{MODELS[model]}"', out)
    n = len(re.findall(r"(?m)^  narrate: (?:true|false)", out))
    if n == 1:
        out = re.sub(r"(?m)^  narrate: (?:true|false).*$",
                     "  narrate: false                # generated narration OFF (REPORTING.md §11.6); reports only", out)
    elif n == 0:
        out = re.sub(r"(?m)^(  report_workers: \d+.*)$",
                     r"\1\n  narrate: false                # generated narration OFF (REPORTING.md §11.6); reports only", out, count=1)
    else:
        raise SystemExit("several narrate lines")
    return out


if __name__ == "__main__":
    path = sys.argv[1]
    model = sys.argv[sys.argv.index("--model") + 1] if "--model" in sys.argv else "qwen35-2b"
    src = open(path, encoding="utf-8").read()
    new = patch(src, model)
    changed = [(a, b) for a, b in zip(src.splitlines(), new.splitlines()) if a != b]
    if "--check" in sys.argv:
        print("\n".join(f"- {a}\n+ {b}" for a, b in changed) or "no change")
        sys.exit(0)
    open(path, "w", encoding="utf-8", newline="\n").write(new)
    print(f"patched {len(changed)} line(s)")
