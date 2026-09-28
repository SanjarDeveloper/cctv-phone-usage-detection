"""Every Settings field, driven like the UI: valid values round-trip into the merged config, invalid ones are refused,
restart flags are correct, and the consumers accept the values (posture validation, identity clamps)."""
import pathlib

import pytest
import yaml

from app.settings import LIVE, SCHEMA, Settings, get_path

ROOT = pathlib.Path(__file__).resolve().parents[1]


def ui_values(typ, extra):
    if typ == "bool":
        return [True, False]
    if typ == "select":
        return list(extra["options"])
    if typ == "text":
        return ["Is the person holding a phone? Answer yes or no."]
    lo, hi = extra.get("min", 0), extra.get("max", 10)
    mid = (lo + hi) / 2
    return [lo, hi, int(mid) if typ == "int" else round(mid, 3)]


@pytest.fixture
def settings(tmp_path):
    base = yaml.safe_load((ROOT / "config.yaml").read_text(encoding="utf-8"))
    return Settings(base, str(tmp_path / "settings.json"))


@pytest.mark.parametrize("field", SCHEMA, ids=[f[1] for f in SCHEMA])
def test_every_field_round_trips_and_rejects_bad_values(settings, field):
    _, key, _, typ, extra, live, _ = field
    for v in ui_values(typ, extra):
        clean, restart = settings.update({key: v})
        assert get_path(settings.merged(), key) == clean[key] == v
        assert restart == (not live) and (key in LIVE) == live
    if typ in ("int", "float"):
        for bad in (extra.get("min", 0) - 1, extra.get("max", 10) + 1):
            if ("min" in extra and bad < extra["min"]) or ("max" in extra and bad > extra["max"]):
                with pytest.raises(ValueError):
                    settings.update({key: bad})
    if typ == "select":
        with pytest.raises(ValueError):
            settings.update({key: "not-an-option"})
    settings.reset([key])
    assert key not in settings.overrides


def test_settings_persist_across_restart(settings, tmp_path):
    settings.update({"episode.usage_s": 4.5, "reid.engine.appearance_auto_confirm": True})
    base = yaml.safe_load((ROOT / "config.yaml").read_text(encoding="utf-8"))
    again = Settings(base, str(tmp_path / "settings.json"))
    m = again.merged()
    assert get_path(m, "episode.usage_s") == 4.5 and get_path(m, "reid.engine.appearance_auto_confirm") is True


def test_posture_accepts_every_threshold_the_ui_allows(settings):
    from app.posture.service import validate
    f = next(x for x in SCHEMA if x[1] == "sleep_posture.episode.threshold_s")
    for v in ui_values(f[3], f[4]):
        settings.update({f[1]: v})
        validate(settings.merged()["sleep_posture"])          # must not raise


def test_episode_settings_build_a_valid_episode_config(settings):
    from app.episodes import EpisodeConfig
    for f in [x for x in SCHEMA if x[1].startswith("episode.")]:
        for v in ui_values(f[3], f[4]):
            settings.update({f[1]: v})
            e = settings.merged()["episode"]
            EpisodeConfig(**{k: val for k, val in e.items() if k in EpisodeConfig.__dataclass_fields__})

