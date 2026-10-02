import urllib.request, json, os

key_path = "/media/egox/42/NUMENOR_LLM/run/api_key" if os.path.exists("/media/egox/42/NUMENOR_LLM/run/api_key") else "/app/data/llm_api_key"
key = open(key_path).read().strip()

def count(messages, tools=None):
    payload = {"model": "qwen3.5-4b-q4_k_m", "messages": messages, "temperature": 0, "max_tokens": 1}
    if tools:
        payload["tools"] = tools
    req = urllib.request.Request(
        "http://127.0.0.1:8766/v1/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"}
    )
    with urllib.request.urlopen(req) as resp:
        return json.loads(resp.read().decode())["usage"]["prompt_tokens"]

from test_prompt_tokens import TOOLS, SYSTEM

print("1. Only user msg:", count([{"role": "user", "content": "Bugun qancha?"}]))
print("2. User + short system:", count([{"role": "system", "content": "Call get_report."}, {"role": "user", "content": "Bugun qancha?"}]))
print("3. User + full SYSTEM prompt:", count([{"role": "system", "content": SYSTEM}, {"role": "user", "content": "Bugun qancha?"}]))
print("4. User + 1 tool (no system):", count([{"role": "user", "content": "Bugun qancha?"}], tools=[TOOLS[0]]))
print("5. User + 2 tools (no system):", count([{"role": "user", "content": "Bugun qancha?"}], tools=TOOLS))
print("6. User + short system + 1 tool:", count([{"role": "system", "content": "Call get_report."}, {"role": "user", "content": "Bugun qancha?"}], tools=[TOOLS[0]]))
print("7. User + full SYSTEM + 2 tools:", count([{"role": "system", "content": SYSTEM}, {"role": "user", "content": "Bugun qancha?"}], tools=TOOLS))
