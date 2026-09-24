"""Timestamped traces of the episode rule on hand-built evidence sequences (no model involved).

    python scripts/episode_scenarios.py

Each line: capture time, answer, supported use, elapsed span (first->last yes), state, transition.
Answers older than judge.max_result_age_s are dropped before they reach this rule (app/main.py).
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from app.episodes import NEG, POS, UNK, EpisodeConfig, EpisodeManager  # noqa: E402

CFG = EpisodeConfig(usage_s=3.0, pos_ttl_s=1.2, pause_max_s=2.5, neg_reset_n=2, neg_debounce_n=1,
                    neg_window_s=3.0, end_s=6.0)
SC = {
    "continuous use (yes every 0.5 s)": [(i * 0.5, POS) for i in range(8)],
    "alternating yes/no": [(i * 0.5, POS if i % 2 == 0 else NEG) for i in range(10)],
    "brief occlusion (2 uncertain answers)": [(0.0, POS), (0.5, POS), (1.0, POS), (1.5, UNK), (2.0, UNK),
                                              (2.5, POS), (3.0, POS), (3.5, POS), (4.0, POS), (4.5, POS)],
    "one isolated misread 'no'": [(0.0, POS), (0.5, POS), (1.0, POS), (1.5, NEG), (2.0, POS), (2.5, POS),
                                  (3.0, POS), (3.5, POS), (4.0, POS)],
    "sustained 'no' (2 in a row)": [(0.0, POS), (0.5, POS), (1.0, POS), (1.5, NEG), (2.0, NEG), (2.5, POS)],
    "long missing evidence (3 s gap)": [(0.0, POS), (0.5, POS), (1.0, POS), ("tick", 3.6), (4.0, POS),
                                        (4.5, POS), (5.0, POS)],
    "delayed / out-of-order answer": [(0.0, POS), (0.5, POS), (1.5, POS), (1.0, POS), (2.0, POS), (2.5, POS),
                                      (3.0, POS)],
}

for name, seq in SC.items():
    m = EpisodeManager(CFG, session="demo")
    k = m.sighting(0, 1, (0, 0, 10, 10), 0.0)
    print(f"\n### {name}")
    print(f"{'t':>5}  {'answer':7} {'support':>7} {'span':>5}  state      event")
    for t, kind in seq:
        if t == "tick":
            m.sighting(0, 1, (0, 0, 10, 10), kind)
            tr = m.tick(kind)
            print(f"{kind:5.1f}  {'(tick)':7} {'':>6} {'':>5}  {'':10} {' '.join(x.kind + ':' + x.reason for x in tr)}")
            continue
        m.sighting(0, 1, (0, 0, 10, 10), t)
        before = m.stats["out_of_order"]
        tr = m.observe(k, kind, t)
        ep = m.episode_of(k)
        note = " ".join(f"{x.kind}{':' + x.reason if x.reason else ''}" for x in tr)
        if m.stats["out_of_order"] > before:
            note = "REJECTED (older than an answer already applied)"
        print(f"{t:5.1f}  {kind:7} {ep.active_use_s if ep else 0:7.2f} {ep.span_s if ep else 0:5.2f}  "
              f"{ep.state if ep else 'idle':10} {note}")
