import asyncio
import json
import sys
import time

sys.path.insert(0, "/app")

from app.chat.service import Assistant
from app.analytics.queries import Access
from app.chat import agent as AG

cfg = {
    "cameras": [{"name": "office1", "alerts": True, "vlm": True}, {"name": "office2", "alerts": True, "vlm": True}],
    "reporting": {"timezone": "Asia/Tashkent", "day_parts": {"morning": ["06:00", "12:00"], "afternoon": ["12:00", "18:00"], "evening": ["18:00", "24:00"]}, "work_schedule": None},
    "assistant": {"enabled": True, "roles": ["admin", "superadmin"], "employee_report_roles": ["superadmin"], "people_manage_roles": ["admin", "superadmin"],
                  "provider": {"name": "local_llama", "enabled": True, "base_url": "http://127.0.0.1:8766/v1", "model": "qwen3.5-4b-q4_k_m", "api_key_file": "/app/data/llm_api_key", "timeout_s": 35, "max_concurrency": 1},
                  "isolate_reports": False, "general_answers": False, "mode": "agent"}
}

BENCHMARK_QUERIES = [
    # Uzbek queries
    ("Bugun qancha telefon ishlatildi?", "uz", "usage_summary"),
    ("Qaysi kamera eng ko'p ishlatildi?", "uz", "usage_ranking"),
    ("Kechagi kunga nisbatan bugun ko'paydimi?", "uz", "compare_usage"),
    ("Qaysi soatda eng ko'p telefon ishlatildi?", "uz", "usage_trend"),
    ("office2 kamerasida bugun qancha?", "uz", "usage_summary"),
    ("Bugun aniqlash ishladimi?", "uz", "monitoring_coverage"),
    ("Eng uzun hodisalarni ko'rsat", "uz", "find_incidents"),
    # Russian queries
    ("Сколько времени использовали телефон сегодня?", "ru", "usage_summary"),
    ("Какая камера самая активная?", "ru", "usage_ranking"),
    ("Сравни со вчерашним днем", "ru", "compare_usage"),
    ("В какие часы больше всего нарушений?", "ru", "usage_trend"),
    ("Покажи самые длинные инциденты", "ru", "find_incidents"),
    # English queries
    ("How much phone usage today?", "en", "usage_summary"),
    ("Which camera had the most phone usage?", "en", "usage_ranking"),
    ("Compare today with yesterday", "en", "compare_usage"),
    ("What are the peak hours of usage?", "en", "usage_trend"),
]

CONVERSATIONAL_QUERIES = [
    ("Assalomu alaykum", "uz", "greeting"),
    ("Siz kimsiz?", "uz", "capabilities"),
    ("Здравствуйте!", "ru", "greeting"),
    ("Кто ты?", "ru", "capabilities"),
    ("Hello!", "en", "greeting"),
    ("Who are you?", "en", "capabilities"),
]

async def run_eval():
    svc = Assistant(lambda: cfg, "/app/data/phonewatch_ds.db", "/tmp/test_final_eval.db")
    access = Access(username="superadmin", role="superadmin", cameras=("office1", "office2"), employee_reports=True, phone_cameras=("office1", "office2"))
    
    print("=" * 60)
    print("1. EVALUATING CONVERSATIONAL GREETINGS & SYSTEM INTRO (R2)")
    print("=" * 60)
    conv = svc.create_conversation("superadmin")
    conv_pass = 0
    for q, lang, expected_kind in CONVERSATIONAL_QUERIES:
        res = await svc.ask(access, conv["id"], question=q, lang=lang)
        kind = res.get("kind")
        text = res.get("text", "")
        # Disclaimers like 'Barcha raqamlar davr...' or 'Every number comes from...' should NOT be present
        has_boilerplate = "Barcha raqamlar" in text or "Все числа берутся" in text or "Every number comes from" in text
        status = "PASS" if kind == expected_kind and not has_boilerplate else "FAIL"
        if status == "PASS":
            conv_pass += 1
        print(f"[{status}] Q: '{q}' ({lang}) -> kind={kind}, boilerplate={has_boilerplate}")
        print(f"       Preview: {text[:100]}...")
    print(f"\nConversational Pass Rate: {conv_pass}/{len(CONVERSATIONAL_QUERIES)} ({(conv_pass/len(CONVERSATIONAL_QUERIES))*100:.1f}%)")

    print("\n" + "=" * 60)
    print("2. EVALUATING BENCHMARK TOOL CALLING & PROMPT TOKENS (R1)")
    print("=" * 60)
    bench_pass = 0
    token_counts = []
    latencies = []
    
    for q, lang, expected_rep in BENCHMARK_QUERIES:
        c_inst = svc.create_conversation("superadmin")
        t0 = time.time()
        res = await svc.ask(access, c_inst["id"], question=q, lang=lang)
        elapsed = time.time() - t0
        
        rep = res.get("report")
        trace = svc.last_trace or {}
        agent_steps = trace.get("agent_steps") or []
        tokens_in = agent_steps[0]["tokens_in"] if agent_steps else 0
        token_counts.append(tokens_in)
        latencies.append(elapsed)
        
        status = "PASS" if rep == expected_rep and (tokens_in < 450 or tokens_in == 0) else "FAIL"
        if status == "PASS":
            bench_pass += 1
        print(f"[{status}] Q: '{q}' ({lang}) -> report={rep} (expected={expected_rep}), tokens_in={tokens_in}, time={elapsed:.2f}s")

    print(f"\nTool Calling Accuracy: {bench_pass}/{len(BENCHMARK_QUERIES)} ({(bench_pass/len(BENCHMARK_QUERIES))*100:.1f}%)")
    print(f"Max Prompt Tokens: {max(token_counts)} (Constraint: < 450 tokens)")
    print(f"Avg CPU Ingestion / Response Time: {sum(latencies)/len(latencies):.2f}s (Constraint: < 6s)")

    print("\n" + "=" * 60)
    print("3. EVALUATING ZERO-HALLUCINATION GUARDRAILS (R3)")
    print("=" * 60)
    # Test ground_check() validator directly with clean evidence vs manipulated numbers/names
    ev_clean = '{"report": "usage_summary", "facts": ["Today: 2 incidents, 45 seconds total phone use recorded on office1, office2."], "values": {"incident_count": 2, "supported_duration": 45}}'
    names = {"office1", "office2", "Alice", "Bob"}
    allowed = {"office1", "office2"}
    
    # Valid output
    valid_text = "Bugun office1 va office2 kameralarida 2 ta hodisa va 45 soniya foydalanish qayd etildi."
    r_valid = AG.ground_check(valid_text, ev_clean, "Bugun qancha?", names, allowed)
    print(f"Valid grounded text check: reason={r_valid} -> {'PASSED (Allowed)' if r_valid is None else 'FAILED'}")

    # Manipulated number: 99 instead of 2 / 45
    hallu_number = "Bugun office1 kamerasida 99 ta hodisa qayd etildi."
    r_num = AG.ground_check(hallu_number, ev_clean, "Bugun qancha?", names, allowed)
    print(f"Hallucinated number (99) check: reason={r_num} -> {'PASSED (Rejected)' if r_num is not None else 'FAILED'}")

    # Invented person name: Alice (not in evidence)
    hallu_name = "Bugun Alice 45 soniya telefon ishlatdi."
    r_name = AG.ground_check(hallu_name, ev_clean, "Bugun qancha?", names, allowed)
    print(f"Hallucinated name (Alice) check: reason={r_name} -> {'PASSED (Rejected)' if r_name is not None else 'FAILED'}")

    # Manipulated time: 100 minutes
    hallu_time = "Bugun 100 daqiqa foydalanildi."
    r_time = AG.ground_check(hallu_time, ev_clean, "Bugun qancha?", names, allowed)
    print(f"Hallucinated duration (100) check: reason={r_time} -> {'PASSED (Rejected)' if r_time is not None else 'FAILED'}")

    r3_passed = (r_valid is None) and (r_num is not None) and (r_name is not None) and (r_time is not None)
    print(f"\nR3 Grounding Guardrail Result: {'100% PASS' if r3_passed else 'FAIL'}")

    print("\n" + "=" * 60)
    print("ALL EVALUATIONS COMPLETE")
    print("=" * 60)

asyncio.run(run_eval())
