import asyncio
import json
import os
import sys
import types
import time

sys.path.insert(0, "/app")

from app.chat.service import Assistant, Access

def make_assistant(db_path, asst_db):
    cfg = {
        "reporting": {
            "timezone": "Asia/Tashkent",
            "day_parts": {
                "morning": ["06:00", "12:00"],
                "afternoon": ["12:00", "18:00"],
                "evening": ["18:00", "24:00"]
            },
        },
        "assistant": {
            "enabled": True,
            "roles": ["admin", "superadmin"],
            "employee_report_roles": ["superadmin"],
            "people_manage_roles": ["admin", "superadmin"],
            "provider": {
                "name": "local_llama",
                "enabled": True,
                "base_url": "http://127.0.0.1:8766/v1",
                "model": "qwen3.5-4b-q4_k_m",
                "api_key_file": "/app/data/llm_api_key",
                "timeout_s": 25,
                "max_concurrency": 1
            },
            "isolate_reports": False,
            "general_answers": False,
            "mode": "agent"
        }
    }
    cams = [{"name": "office2", "alerts": True, "vlm": True},
            {"name": "office1", "alerts": True, "vlm": True}]
    return Assistant(lambda: cfg, db_path, asst_db, session_id=lambda: "s1", get_cams=lambda: cams)

async def run_live_test():
    db_path = "/app/data/phonewatch_ds.db"
    asst_db = "/tmp/test_asst_domains.db"
    if os.path.exists(asst_db):
        try:
            os.remove(asst_db)
        except Exception:
            pass
        
    svc = make_assistant(db_path, asst_db)
    
    access = Access(username="superadmin", role="superadmin", cameras=("office1", "office2"),
                    employee_reports=True, phone_cameras=("office1", "office2"))
    
    conv = svc.create_conversation("superadmin")
    cid = conv["id"]
    
    test_queries = [
        {"domain": "Sleep (UZ)", "lang": "uz", "prompt": "Bugun kimdir ish joyida uxladimi yoki boshini stolga qo'ydimi?"},
        {"domain": "Zones (UZ)", "lang": "uz", "prompt": "Bugun zonalar bo'yicha tahlilni ko'rsat"},
        {"domain": "Shifts (UZ)", "lang": "uz", "prompt": "Bugungi smena bo'yicha umumiy hisobot"},
        {"domain": "Sleep (RU)", "lang": "ru", "prompt": "Кто-нибудь спал на рабочем месте сегодня?"},
        {"domain": "Zones (RU)", "lang": "ru", "prompt": "Покажи аналитику по зонам за сегодня"},
        {"domain": "Shifts (RU)", "lang": "ru", "prompt": "Сводка по сменам за сегодня"},
    ]
    
    print(f"=== ENTERPRISE DOMAINS LIVE TEST (Conv: {cid}) ===")
    
    for i, tq in enumerate(test_queries, 1):
        print(f"\n--- [{i}/{len(test_queries)}] {tq['domain']} ---")
        print(f"Query: \"{tq['prompt']}\"")
        t0 = time.time()
        try:
            res = await svc.ask(access, cid, question=tq["prompt"], lang=tq["lang"])
            dt = round(time.time() - t0, 2)
            kind = res.get("kind", "")
            code = res.get("code", "")
            reports = [r.get("report") for r in res.get("reports", [])]
            text = res.get("text", "")
            print(f"Latency: {dt}s | Kind: {kind} | Code: {code} | Reports: {reports}")
            print(f"Response:\n{text}")
        except Exception as e:
            print(f"ERROR: {e}")
            import traceback
            traceback.print_exc()

    print("\n=== LIVE TEST FINISHED ===")

asyncio.run(run_live_test())
