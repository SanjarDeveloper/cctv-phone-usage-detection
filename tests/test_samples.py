import tarfile

from app.samples import SampleStore, feedback_labels, should_keep


def test_keep_policy():
    assert should_keep("yes", 100, None, 10, 0.0)                         # yes always kept
    assert should_keep("unknown", 100, None, 10, 0.0)
    assert not should_keep("no", 100, None, 10, 0.0)                      # no: only the sampled share
    assert should_keep("no", 100, None, 10, 0.1, rng=lambda: 0.05)
    assert not should_keep("yes", 105, (100, "yes"), 10, 1.0)             # same verdict too soon: duplicate
    assert should_keep("yes", 111, (100, "yes"), 10, 1.0)                 # interval passed
    assert should_keep("yes", 101, (100, "no"), 10, 1.0)                  # verdict changed: always keep


def test_feedback_mapping():
    assert feedback_labels("correct") == ("yes", ("yes", "unknown"))      # 'no' moments may be real pauses
    assert feedback_labels("false_alarm")[0] == "no"
    assert feedback_labels("other") == (None, ())


def _store(tmp_path):
    return SampleStore(str(tmp_path / "db.sqlite"), str(tmp_path / "samples"))


def _add(st, t, verdict, track=7):
    return st.add(t, "office2", track, verdict, verdict, 100.0, "q", 0.5, 756, b"\xff\xd8jpg")


def test_propagation_labels_episode_and_respects_manual(tmp_path):
    st = _store(tmp_path)
    a = _add(st, 1000, "yes"); b = _add(st, 1002, "no"); c = _add(st, 1004, "unknown")
    other = _add(st, 1003, "yes", track=9); late = _add(st, 2000, "yes")
    manual = _add(st, 1005, "yes"); st.label(manual, "no", "manual")
    n = st.propagate("office2", 7, 999, 1010, "correct", event_id=5)
    assert n == 2                                                          # a + c; b is 'no', manual untouched
    assert st.get(a)["label"] == "yes" and st.get(c)["label"] == "yes" and st.get(b)["label"] is None
    assert st.get(other)["label"] is None and st.get(late)["label"] is None
    assert st.get(manual)["label"] == "no"                                 # a human label is never overwritten
    st.propagate("office2", 7, 999, 1010, "false_alarm", event_id=5)       # operator changed their mind
    assert st.get(a)["label"] == "no" and st.get(b)["label"] == "no"


def test_queue_order_purge_and_export(tmp_path):
    st = _store(tmp_path)
    n1 = _add(st, 1, "no"); y1 = _add(st, 2, "yes"); u1 = _add(st, 3, "unknown")
    assert [r["id"] for r in st.queue()] == [u1, y1, n1]                   # most informative first
    st.label(y1, "yes"); st.label(n1, "no")
    assert st.purge(max_gb=100, keep_days=1) == 1                          # only the unlabelled old one goes
    assert st.get(y1) and st.get(n1) and st.get(u1) is None
    p = st.export(str(tmp_path / "exp"))
    names = tarfile.open(p).getnames()
    assert "manifest.csv" in names and any(n.startswith("yes/") for n in names) and any(n.startswith("no/") for n in names)
    s = st.stats()
    assert s["total"] == 2 and s["vlm_agreement"] == 1.0


def test_judge_comparison_on_same_crops(tmp_path):
    from app.samples import compare_judges
    rows = [{"verdict": "yes", "yolo_reason": "phone_in_hand", "label": "yes"},
            {"verdict": "yes", "yolo_reason": "no_phone", "label": "no"},
            {"verdict": "yes", "yolo_reason": "phone_far", "label": "no"},
            {"verdict": "no", "yolo_reason": "phone_in_hand", "label": "yes"}]
    c = compare_judges(rows)
    assert c["n"] == 4
    assert c["vlm"]["fp"] == 2 and c["vlm"]["fn"] == 1
    assert c["fpi_rule"]["fp"] == 0 and c["fpi_rule"]["fn"] == 0 and c["fpi_rule"]["accuracy"] == 1.0
    st = SampleStore(str(tmp_path / "d.sqlite"), str(tmp_path / "s"))
    sid = st.add(1, "office2", 1, "yes", "yes", 1.0, "q", 0.5, 378, b"x", yolo_reason="phone_in_hand")
    assert st.get(sid)["yolo_reason"] == "phone_in_hand"
