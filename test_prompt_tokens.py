import urllib.request, json, os

key_path = '/app/data/llm_api_key' if os.path.exists('/app/data/llm_api_key') else '/media/egox/42/NUMENOR_LLM/run/api_key'
key = open(key_path).read().strip()

TOOLS = [
    {"type": "function", "function": {
        "name": "get_report",
        "description": "Run report: summary, compare, ranking, incidents, trend, coverage, notifications",
        "parameters": {"type": "object", "required": ["report"], "properties": {
            "report": {"enum": ["summary", "compare", "ranking", "incidents", "trend", "coverage", "notifications", "details"]},
            "period": {"type": "string"},
            "compare_to": {"type": "string"},
            "cameras": {"type": "array", "items": {"type": "string"}},
            "exclude_cameras": {"type": "array", "items": {"type": "string"}},
            "people": {"type": "array", "items": {"type": "string"}},
            "exclude_people": {"type": "array", "items": {"type": "string"}},
            "group_by": {"enum": ["camera", "employee"]},
            "by": {"enum": ["time", "incidents"]},
            "order": {"enum": ["longest", "latest", "earliest"]},
            "limit": {"type": "integer"},
            "bucket": {"enum": ["hour", "day", "hour_of_day"]},
            "incident_id": {"type": "integer"}}}}},
    {"type": "function", "function": {
        "name": "explain_metric", "description": "Definition of metric",
        "parameters": {"type": "object", "required": ["term"], "properties": {
            "term": {"type": "string"}}}}}
]

SYSTEM = """Numenor assistant for office phone monitoring. Call get_report.
Examples:
- "Bugun qancha / nechta telefon ishlatildi?": get_report(report="summary", period="today")
- "Qaysi kamera eng ko'p ishlatildi?": get_report(report="ranking", group_by="camera", period="today")
- "Kim eng ko'p telefon ishlatdi?": get_report(report="ranking", group_by="employee", period="today")
- "Qaysi soatda eng ko'p / Pik soatlar?": get_report(report="trend", bucket="hour_of_day", period="today")
- "Kechagi kunga nisbatan bugun ko'paydimi?": get_report(report="compare", period="today", compare_to="yesterday")
- "office2 kamerasida bugun qancha?": get_report(report="summary", period="today", cameras=["office2"])
- "Bugun aniqlash ishladimi?": get_report(report="coverage", period="today")
- "Eng uzun hodisalarni ko'rsat": get_report(report="incidents", period="today", order="longest")"""

ctx = "[date: 2026-10-01; cams: office1, office2]"
q = "Kechagi kunga nisbatan bugun telefon ishlatish ko'paydimi yoki kamaydimi?"
messages = [{'role': 'system', 'content': SYSTEM}, {'role': 'user', 'content': f"{ctx}\n{q}"}]
payload = {
    'model': 'qwen3.5-4b-q4_k_m',
    'messages': messages,
    'tools': TOOLS,
    'temperature': 0,
    'max_tokens': 10
}
req = urllib.request.Request(
    'http://127.0.0.1:8766/v1/chat/completions',
    data=json.dumps(payload).encode('utf-8'),
    headers={'Authorization': 'Bearer ' + key, 'Content-Type': 'application/json'}
)
with urllib.request.urlopen(req) as resp:
    data = json.loads(resp.read().decode())
    u = data.get('usage', {})
    print("prompt_tokens with all properties:", u.get('prompt_tokens'))
