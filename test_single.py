import asyncio, time
from app.chat.service import Assistant
from app.analytics.queries import Access

cfg = {
    "cameras": [{"name": "office1", "alerts": True, "vlm": True}, {"name": "office2", "alerts": True, "vlm": True}],
    "reporting": {"timezone": "Asia/Tashkent", "day_parts": {"morning": ["06:00", "12:00"], "afternoon": ["12:00", "18:00"], "evening": ["18:00", "24:00"]}, "work_schedule": None},
    "assistant": {"enabled": True, "roles": ["admin", "superadmin"], "employee_report_roles": ["superadmin"], "people_manage_roles": ["admin", "superadmin"],
                  "provider": {"name": "local_llama", "enabled": True, "base_url": "http://127.0.0.1:8766/v1", "model": "qwen3.5-4b-q4_k_m", "api_key_file": "/app/data/llm_api_key", "timeout_s": 35, "max_concurrency": 1},
                  "isolate_reports": False, "general_answers": False, "mode": "agent"}
}

async def run():
    svc = Assistant(lambda: cfg, "/app/data/phonewatch_ds.db", "/tmp/test_q_compare.db")
    access = Access(username="superadmin", role="superadmin", cameras=("office1", "office2"), employee_reports=True, phone_cameras=("office1", "office2"))
    c = svc.create_conversation("superadmin")
    t0 = time.time()
    res = await svc.ask(access, c["id"], question="Сравни со вчерашним днем", lang="ru")
    print("Time:", f"{time.time() - t0:.2f}s", "Report:", res.get("report"), "Tokens:", svc.last_trace["agent_steps"][0]["tokens_in"])

asyncio.run(run())
