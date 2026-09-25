
### acceptance
| metric | qwen3-1.7b | qwen35-2b |
|---|---|---|
| turns | 41 | 41 |
| C final correct (en) | 20/23 | 20/23 |
| C final correct (ru) | 9/10 | 8/10 |
| C final correct (uz) | 8/8 | 8/8 |
| C final correct (all) | 37/41 | 36/41 |
| B validated correct | 38/41 | 36/41 |
| A raw model correct (re-scored) | 5/40 | 6/40 |
| silent scope changes | 0 | 0 |
| clarified instead of answering | 3 | 2 |
| rule overrides | {'context_follow_up': 6, 'mixed_unrelated_part': 2, 'judgement_request': 2, 'multi_clause_scope': 1} | {'context_follow_up': 6, 'mixed_unrelated_part': 2, 'judgement_request': 2} |
| model errors (fallback to rules) | 0 | 0 |
| interpretation p50 / p90 s | 4.03 / 5.43 | 4.31 / 11.02 |
| end-to-end turn p50 / p90 s | 4.05 / 5.45 | 4.1 / 11.04 |
| queue wait max ms | 0 | 0 |
| tokens in / out p50 | 811.5 / 48.0 | 842.0 / 39.0 |

qwen3-1.7b final failures:
- `A-e5#3` 'Now across all cameras.' -> report: B: 3 plans, expected 1; C: 3 requests executed, expected 1  (raw: `{"intent": "answer", "requests": [{"report": "usage_summary", "cameras": ["office2", "office3", "office1"], "review": "default", "group_by": "camera"}, {"report`)
- `A-e10#1` 'Alisher Karimov' -> clarify: B: kind clarify not in ('report',); C: kind 'clarify' not in ('report',)  (raw: `null`)
- `A-e11#0` 'How much phone usage today for Carol?' -> report: C: value supported_s 0.0 != 6.0  (raw: `{"intent": "answer", "requests": [{"report": "usage_summary", "cameras": ["office2", "office3", "office1"], "exclude_employees": ["Carol"], "group_by": "employe`)
- `A-r8#0` 'Сколько использования сегодня с 10 до 11?' -> report: B: 3 plans, expected 1; C: 3 requests executed, expected 1  (raw: `{"intent": "answer", "requests": [{"report": "usage_summary", "cameras": ["office2", "office3", "office1"], "group_by": "employee", "order": "latest", "bucket":`)

qwen35-2b final failures:
- `A-e3#0` 'How many incidents were there on Monday?' -> report: B: 3 plans, expected 1; C: 3 requests executed, expected 1  (raw: `{"intent": "answer", "requests": [{"report": "find_incidents", "focus": "time"}, {"report": "find_incidents", "focus": "time"}, {"report": "find_incidents", "fo`)
- `A-e4#0` 'How much phone usage next Friday?' -> out_of_scope: B: kind out_of_scope not in ('clarify',); C: kind 'out_of_scope' not in ('clarify',)  (raw: `{"intent": "out_of_scope", "requests": [], "uses_context": false, "out_of_scope_reason": "unrelated", "declined_unrelated": false}`)
- `A-e8#0` 'How much phone usage today between 9 and 10?' -> report: B: 2 plans, expected 1; C: 2 requests executed, expected 1  (raw: `{"intent": "answer", "requests": [{"report": "usage_summary", "cameras": ["office2", "office3", "office1"], "order": "longest", "bucket": "hour", "focus": "time`)
- `A-r2#0` 'Сколько использования было в прошлый вторник?' -> out_of_scope: B: kind out_of_scope not in ('report', 'clarify'); C: kind 'out_of_scope' not in ('report', 'clarify')  (raw: `{"intent": "out_of_scope", "requests": [], "uses_context": false, "out_of_scope_reason": "unrelated", "declined_unrelated": false}`)
- `A-r8#0` 'Сколько использования сегодня с 10 до 11?' -> report: B: 2 plans, expected 1; C: 2 requests executed, expected 1  (raw: `{"intent": "answer", "requests": [{"report": "usage_summary", "cameras": ["office2", "office3", "office1"], "order": "longest", "bucket": "hour", "focus": "time`)

### regression
| metric | qwen3-1.7b | qwen35-2b |
|---|---|---|
| turns | 15 | 15 |
| C final correct (en) | 10/12 | 11/12 |
| C final correct (ru) | 0/0 | 0/0 |
| C final correct (uz) | 3/3 | 3/3 |
| C final correct (all) | 13/15 | 14/15 |
| B validated correct | 14/15 | 14/15 |
| A raw model correct (re-scored) | 1/14 | 2/14 |
| silent scope changes | 0 | 0 |
| clarified instead of answering | 2 | 2 |
| rule overrides | {'context_follow_up': 2, 'mixed_unrelated_part': 1} | {'context_follow_up': 2, 'mixed_unrelated_part': 1} |
| model errors (fallback to rules) | 0 | 0 |
| interpretation p50 / p90 s | 5.13 / 7.41 | 4.72 / 9.16 |
| end-to-end turn p50 / p90 s | 4.19 / 7.43 | 4.62 / 9.18 |
| queue wait max ms | 0 | 0 |
| tokens in / out p50 | 808.0 / 58.0 | 840.0 / 48.5 |

qwen3-1.7b final failures:
- `R-ambig#1` 'Alisher Umarov' -> clarify: B: kind clarify not in ('report',); C: kind 'clarify' not in ('report',)  (raw: `null`)
- `R-revoke#0` 'How much phone usage today for Alice?' -> report: C: value supported_s 0.0 != 10.0  (raw: `{"intent": "answer", "requests": [{"report": "usage_summary", "cameras": ["office2", "office3", "office1"], "exclude_employees": ["Alice"], "group_by": "employe`)

qwen35-2b final failures:
- `R-excl-cam#0` 'How much phone usage today excluding office2?' -> report: B: 3 plans, expected 1; C: 3 requests executed, expected 1  (raw: `{"intent": "answer", "requests": [{"report": "find_incidents", "order": "longest", "limit": 1, "focus": "time"}, {"report": "usage_summary", "cameras": ["office`)

### holdout
| metric | qwen3-1.7b | qwen35-2b |
|---|---|---|
| turns | 57 | 57 |
| C final correct (en) | 29/33 | 29/33 |
| C final correct (ru) | 13/13 | 13/13 |
| C final correct (uz) | 11/11 | 11/11 |
| C final correct (all) | 53/57 | 53/57 |
| B validated correct | 57/57 | 57/57 |
| A raw model correct (re-scored) | n/a (legacy expectations have no raw-model check) | n/a (legacy expectations have no raw-model check) |
| silent scope changes | 0 | 0 |
| clarified instead of answering | 5 | 4 |
| rule overrides | {'context_follow_up': 12, 'mixed_unrelated_part': 4, 'unrelated_not_greeting': 1} | {'context_follow_up': 12, 'mixed_unrelated_part': 4} |
| model errors (fallback to rules) | 0 | 0 |
| interpretation p50 / p90 s | 4.22 / 8.39 | 3.57 / 7.7 |
| end-to-end turn p50 / p90 s | 4.09 / 7.14 | 3.5 / 7.6 |
| queue wait max ms | 0 | 0 |
| tokens in / out p50 | 810.5 / 51.0 | 841.0 / 39.0 |

qwen3-1.7b final failures:
- `e8#1` 'Alisher Umarov' -> clarify:   (raw: `null`)
- `e16#1` 'And yesterday?' -> report:   (raw: `{"intent": "answer", "requests": [{"report": "usage_summary", "cameras": ["office2", "office3", "office1"], "group_by": "employee", "metric": "incident_count", `)
- `e18#0` 'Which camera had the most incidents yesterday?' -> clarify:   (raw: `{"intent": "answer", "requests": [{"report": "incident_details", "group_by": "camera", "order": "latest", "limit": 1, "focus": "time"}, {"report": "usage_summar`)
- `e20#0` 'latest incidents on office3' -> report:   (raw: `{"intent": "answer", "requests": [{"report": "find_incidents", "order": "latest", "limit": 5, "focus": "time"}, {"report": "find_incidents", "order": "latest", `)

qwen35-2b final failures:
- `e13#1` 'What can you do?' -> greeting:   (raw: `{"intent": "greeting", "requests": [], "uses_context": false, "declined_unrelated": false}`)
- `e16#1` 'And yesterday?' -> report:   (raw: `{"intent": "answer", "requests": [], "uses_context": true, "declined_unrelated": false}`)
- `e18#0` 'Which camera had the most incidents yesterday?' -> report:   (raw: `{"intent": "answer", "requests": [{"report": "find_incidents", "order": "latest", "focus": "incidents"}], "uses_context": false, "declined_unrelated": false}`)
- `e22#0` 'How much phone usage today, and which camera had the most?' -> clarify:   (raw: `{"intent": "answer", "requests": [{"report": "usage_summary", "period": {"kind": "today", "date": "2026-09-24", "part": "afternoon"}, "cameras": ["office2", "of`)