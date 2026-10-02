import urllib.request, json, os

key_path = "/media/egox/42/NUMENOR_LLM/run/api_key" if os.path.exists("/media/egox/42/NUMENOR_LLM/run/api_key") else "/app/data/llm_api_key"
key = open(key_path).read().strip()

def count_and_call(messages, tools):
    payload = {"model": "qwen3.5-4b-q4_k_m", "messages": messages, "temperature": 0, "max_tokens": 100, "tools": tools}
    req = urllib.request.Request(
        "http://127.0.0.1:8766/v1/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"}
    )
    with urllib.request.urlopen(req) as resp:
        res = json.loads(resp.read().decode())
        tokens = res["usage"]["prompt_tokens"]
        msg = res["choices"][0]["message"]
        tc = (msg.get("tool_calls") or [{}])[0]
        func = tc.get("function", {})
        return tokens, func.get("name"), func.get("arguments")

tools_min = [
    {"type": "function", "function": {
        "name": "get_report",
        "description": "Report",
        "parameters": {"type": "object", "required": ["report"], "properties": {
            "report": {"enum": ["summary", "compare", "ranking", "trend", "coverage", "incidents"]},
            "period": {"type": "string"},
            "compare_to": {"type": "string"},
            "cameras": {"type": "array"},
            "group_by": {"enum": ["camera", "employee"]},
            "bucket": {"type": "string"},
            "order": {"type": "string"}}}}}
]

system_min = "Call get_report: Bugun qancha: summary, today; Qaysi kamera: ranking, camera, today; Kechagi: compare, today, yesterday; Pik soat: trend, hour_of_day, today; Hodisa: incidents, longest, today; Aniqlash: coverage, today."

test_qs = [
    ("Bugun qancha telefon ishlatildi?", "summary"),
    ("Qaysi kamera eng ko'p ishlatildi?", "ranking"),
    ("Kechagi kunga nisbatan bugun ko'paydimi?", "compare"),
    ("Qaysi soatda eng ko'p telefon ishlatildi?", "trend"),
    ("office2 kamerasida bugun qancha?", "summary"),
    ("Bugun aniqlash ishladimi?", "coverage"),
    ("Eng uzun hodisalarni ko'rsat", "incidents"),
    ("Сколько времени использовали телефон сегодня?", "summary"),
    ("Какая камера самая активная?", "ranking"),
    ("Сравни со вчерашним днем", "compare"),
    ("В какие часы больше всего нарушений?", "trend"),
    ("How much phone usage today?", "summary"),
    ("Which camera had the most phone usage?", "ranking"),
    ("Compare today with yesterday", "compare"),
    ("What are the peak hours of usage?", "trend"),
]

passed = 0
for q, expected in test_qs:
    user_msg = f"[today: 2026-10-01; cams: office1, office2]\n{q}"
    tokens, name, args = count_and_call([{"role": "system", "content": system_min}, {"role": "user", "content": user_msg}], tools_min)
    try:
        args_dict = json.loads(args or "{}")
    except Exception as e:
        args_dict = {"raw": args, "err": str(e)}
    rep = args_dict.get("report")
    status = "PASS" if rep == expected and tokens < 450 else "FAIL"
    if status == "PASS":
        passed += 1
    print(f"[{status}] tokens={tokens} | rep={rep} (exp={expected}) | args={args}")

print(f"\nFinal: {passed}/{len(test_qs)} PASSED")
