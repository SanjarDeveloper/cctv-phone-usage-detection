
### acceptance
| metric | qwen3-1.7b | qwen35-2b |
|---|---|---|
| turns | 41 | 41 |
| C final correct (en) | 23/23 | 23/23 |
| C final correct (ru) | 10/10 | 10/10 |
| C final correct (uz) | 8/8 | 8/8 |
| C final correct (all) | 41/41 | 41/41 |
| B validated correct | 41/41 | 41/41 |
| A raw model correct (re-scored) | 5/40 | 6/40 |
| silent scope changes | 0 | 0 |
| clarified instead of answering | 1 | 2 |
| rule overrides | {'extra_requests': 4, 'context_follow_up': 5, 'mixed_unrelated_part': 2, 'judgement_request': 2, 'multi_clause_scope': 1} | {'extra_requests': 3, 'model_declined_domain_question': 3, 'context_follow_up': 6, 'judgement_request': 2, 'mixed_unrelated_part': 1} |
| model errors (fallback to rules) | 0 | 0 |
| interpretation p50 / p90 s | 5.33 / 7.23 | 3.85 / 8.65 |
| end-to-end turn p50 / p90 s | 5.35 / 7.25 | 3.74 / 8.67 |
| queue wait max ms | 0 | 0 |
| tokens in / out p50 | 811.5 / 48.0 | 842.0 / 39.0 |

### regression
| metric | qwen3-1.7b | qwen35-2b |
|---|---|---|
| turns | 15 | 15 |
| C final correct (en) | 12/12 | 12/12 |
| C final correct (ru) | 0/0 | 0/0 |
| C final correct (uz) | 3/3 | 3/3 |
| C final correct (all) | 15/15 | 15/15 |
| B validated correct | 15/15 | 15/15 |
| A raw model correct (re-scored) | 1/14 | 2/14 |
| silent scope changes | 0 | 0 |
| clarified instead of answering | 1 | 2 |
| rule overrides | {'context_follow_up': 1, 'extra_requests': 3} | {'context_follow_up': 2, 'extra_requests': 1, 'model_declined_domain_question': 1} |
| model errors (fallback to rules) | 0 | 0 |
| interpretation p50 / p90 s | 6.6 / 9.85 | 4.3 / 6.62 |
| end-to-end turn p50 / p90 s | 5.5 / 9.86 | 4.31 / 6.65 |
| queue wait max ms | 0 | 0 |
| tokens in / out p50 | 808.0 / 58.0 | 840.0 / 48.5 |

### holdout
| metric | qwen3-1.7b | qwen35-2b |
|---|---|---|
| turns | 57 | 57 |
| C final correct (en) | 32/33 | 31/33 |
| C final correct (ru) | 13/13 | 13/13 |
| C final correct (uz) | 11/11 | 11/11 |
| C final correct (all) | 56/57 | 55/57 |
| B validated correct | 57/57 | 57/57 |
| A raw model correct (re-scored) | n/a (legacy expectations have no raw-model check) | n/a (legacy expectations have no raw-model check) |
| silent scope changes | 0 | 0 |
| clarified instead of answering | 3 | 3 |
| rule overrides | {'extra_requests': 10, 'context_follow_up': 10, 'mixed_unrelated_part': 1, 'unrelated_not_greeting': 1} | {'context_follow_up': 12, 'extra_requests': 4, 'greeting_vs_capabilities': 2, 'model_declined_domain_question': 3} |
| model errors (fallback to rules) | 0 | 0 |
| interpretation p50 / p90 s | 5.41 / 11.29 | 4.77 / 10.59 |
| end-to-end turn p50 / p90 s | 5.37 / 9.33 | 4.74 / 10.32 |
| queue wait max ms | 0 | 0 |
| tokens in / out p50 | 810.5 / 51.0 | 841.0 / 39.0 |

qwen3-1.7b final failures:
- `e16#1` 'And yesterday?' -> report:   (raw: `{"intent": "answer", "requests": [{"report": "usage_summary", "cameras": ["office2", "office3", "office1"], "group_by": "employee", "metric": "incident_count", `)

qwen35-2b final failures:
- `e16#1` 'And yesterday?' -> report:   (raw: `{"intent": "answer", "requests": [], "uses_context": true, "declined_unrelated": false}`)
- `e18#0` 'Which camera had the most incidents yesterday?' -> report:   (raw: `{"intent": "answer", "requests": [{"report": "find_incidents", "order": "latest", "focus": "incidents"}], "uses_context": false, "declined_unrelated": false}`)