import json

import pytest

from app.bench import metrics
from app.settings import Settings, coerce

BASE = {"judge": {"mode": "vlm", "crop_margin": 0.5, "crop_max": 756}, "rules": {"usage_seconds": 3.0},
        "alerting": {"max_alerts_per_hour": 60}, "video": {"drop_frame_interval": 10}}


def test_coerce_validates_ranges_and_options():
    assert coerce("judge.crop_margin", "0.3") == 0.3
    assert coerce("judge.crop_max", "378") == 378
    assert coerce("alerting.telegram_enabled", "false") is False
    with pytest.raises(ValueError):
        coerce("judge.crop_max", 300)                 # not an offered size
    with pytest.raises(ValueError):
        coerce("judge.crop_margin", 5)                # out of range
    with pytest.raises(KeyError):
        coerce("judge.nonexistent", 1)


def test_overrides_persist_and_flag_restart(tmp_path):
    p = tmp_path / "s.json"
    s = Settings(BASE, str(p))
    clean, restart = s.update({"judge.crop_margin": "0.3"})
    assert clean == {"judge.crop_margin": 0.3} and restart is False
    _, restart = s.update({"video.drop_frame_interval": 5})
    assert restart is True
    s2 = Settings(BASE, str(p))                          # survives a restart
    m = s2.merged()
    assert m["judge"]["crop_margin"] == 0.3 and m["video"]["drop_frame_interval"] == 5
    assert m["judge"]["prompt"]                          # default filled in
    s2.reset()
    assert Settings(BASE, str(p)).merged()["judge"]["crop_margin"] == 0.5
    assert json.loads(p.read_text()) == {}


def test_metrics_against_labels():
    items = [{"id": "a", "label": "yes"}, {"id": "b", "label": "no"}, {"id": "c", "label": "yes"},
             {"id": "d", "label": None}, {"id": "e", "label": "no"}]
    res = {"a": {"verdict": "yes", "ms": 100}, "b": {"verdict": "yes", "ms": 200}, "c": {"verdict": "unknown", "ms": 300},
           "d": {"verdict": "yes", "ms": 400}, "e": {"verdict": "no", "ms": 500}}
    m = metrics(res, items)
    assert (m["tp"], m["fp"], m["fn"], m["tn"], m["unknown"]) == (1, 1, 1, 1, 1)   # unknown counts as not alerting
    assert m["labelled"] == 4 and m["accuracy"] == 0.5 and m["precision"] == 0.5 and m["recall"] == 0.5
    assert m["ms_median"] == 300                          # timing uses every item, labelled or not
