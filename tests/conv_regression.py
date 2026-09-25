"""REGRESSION SET: the four confirmed scope failures reported on 2026-09-25 plus the earlier fixed cases
(aliases, time windows, day parts, ambiguous names, permission change, unrelated). Same format and
reference time as tests/conv_acceptance.py. These cases were KNOWN before the fixes, so passing them is
not held-out evidence."""
TODAY = {"kind": "today"}
YDAY = {"kind": "yesterday"}
PEOPLE = ["Alisher Karimov", "Alisher Umarov"]

CONVS = [
    # A. employee exclusion (returned Alice's usage)
    {"id": "R-A", "lang": "en", "role": "superadmin", "turns": [
        ("How much phone usage today for everyone except Alice?",
         {"kind": ("report", "clarify"), "req": [{"period": TODAY, "exclude_employees": ["Alice"], "values": {"supported_s": 6.0}}]}),
    ]},
    # B. relative weekday (defaulted to today)
    {"id": "R-B", "lang": "en", "role": "superadmin", "turns": [
        ("How much phone usage last Tuesday?",
         {"kind": ("report", "clarify"), "req": [{"period": {"kind": "date", "date": "2026-09-22"}}], "no_note": "default_period"}),
    ]},
    # C. follow-up scope loss (ranking dropped office2)
    {"id": "R-C", "lang": "uz", "role": "superadmin", "turns": [
        ("Bugun xodimlar jami qancha vaqt telefon ishlatishdi?", {"kind": "report", "req": [{"period": TODAY, "values": {"supported_s": 41.0}}]}),
        ("Faqat office2 uchun.", {"kind": "report", "req": [{"period": TODAY, "cameras": ["office2"], "values": {"supported_s": 36.0}}]}),
        ("Eng ko'p kim ishlatgan?", {"kind": "report", "req": [{"report": "usage_ranking", "period": TODAY, "cameras": ["office2"]}]}),
    ]},
    # D. multi-part scope (combined camera list applied to every request)
    {"id": "R-D", "lang": "en", "role": "superadmin", "turns": [
        ("Show phone usage on office2 today and office3 yesterday.",
         {"kind": ("report", "clarify"), "req": [{"period": TODAY, "cameras": ["office2"]}, {"period": YDAY, "cameras": ["office3"]}]}),
    ]},
    # earlier fixed cases (must stay fixed)
    {"id": "R-alias", "lang": "en", "role": "superadmin", "turns": [
        ("How much phone usage on office 2 today?", {"kind": "report", "req": [{"cameras": ["office2"], "period": TODAY}]}),
    ]},
    {"id": "R-excl-cam", "lang": "en", "role": "superadmin", "turns": [
        ("How much phone usage today excluding office2?", {"kind": "report", "req": [{"cameras": ["office3"], "period": TODAY}]}),
    ]},
    {"id": "R-parts", "lang": "en", "role": "superadmin", "turns": [
        ("Compare today afternoon with yesterday morning.",
         {"kind": ("report", "clarify"), "req": [{"report": "compare_usage", "period": {"kind": "today", "part": "afternoon"},
                                                  "compare_to": {"kind": "yesterday", "part": "morning"}}]}),
    ]},
    {"id": "R-noon", "lang": "en", "role": "superadmin", "turns": [
        ("How much phone usage today before noon?", {"kind": "report", "req": [{"period": {"kind": "today", "to_time": "12:00"}}]}),
    ]},
    {"id": "R-ambig", "lang": "en", "role": "superadmin", "people": True, "turns": [
        ("How much did Alisher use the phone today?", {"kind": "clarify", "code": "which_employee"}),
        ("Alisher Umarov", {"kind": "report", "req": [{"employees": ["Alisher Umarov"], "period": TODAY}]}),
    ]},
    {"id": "R-revoke", "lang": "en", "role": "superadmin", "revoke_employee_after": 0, "turns": [
        ("How much phone usage today for Alice?", {"kind": "report", "req": [{"employees": ["Alice"], "values": {"supported_s": 10.0}}]}),
        ("And yesterday?", {"kind": ("denied", "clarify"), "no_names": True}),
    ]},
    {"id": "R-unrelated", "lang": "en", "role": "superadmin", "turns": [
        ("How much usage today and who won the football?", {"kind": "report", "declined": True,
                                                            "req": [{"report": "usage_summary", "period": TODAY}]}),
    ]},
]
