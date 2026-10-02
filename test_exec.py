import asyncio
from app.chat.service import Assistant
from app.analytics.queries import Access
from app.chat.constraints import Constraints, extract
from app.chat.schemas import TurnPlan, ReportSpec
from app.chat import turn as T
from datetime import date

cfg = {
    "cameras": [{"name": "office1", "alerts": True, "vlm": True}, {"name": "office2", "alerts": True, "vlm": True}],
    "reporting": {"timezone": "Asia/Tashkent", "day_parts": {"morning": ["06:00", "12:00"], "afternoon": ["12:00", "18:00"], "evening": ["18:00", "24:00"]}, "work_schedule": None},
    "assistant": {"enabled": True, "roles": ["admin", "superadmin"], "employee_report_roles": ["superadmin"], "people_manage_roles": ["admin", "superadmin"],
                  "provider": {"name": "local_llama", "enabled": True, "base_url": "http://127.0.0.1:8766/v1", "model": "qwen3.5-4b-q4_k_m", "api_key_file": "/app/data/llm_api_key"},
                  "isolate_reports": False, "general_answers": False, "mode": "agent"}
}

q = "Сравни со вчерашним днем"
access = Access(username="superadmin", role="superadmin", cameras=("office1", "office2"), employee_reports=True, phone_cameras=("office1", "office2"))
c = extract(q, list(access.cameras), date(2026, 10, 1), [])
print("c.periods:", c.periods)
spec = {"report": "compare_usage", "period": {"kind": "today"}, "compare_to": {"kind": "yesterday"}}
tp = TurnPlan(intent="answer", requests=[ReportSpec(**spec)])
tr = T.plan_turn(tp, {}, access, c, q, as_of=1790845758, tz="Asia/Tashkent", day_parts=cfg["reporting"]["day_parts"], work=None, people=[], from_model=True)
print("TR KIND:", tr.kind, "CODE:", tr.code, "PLANS:", tr.plans)
