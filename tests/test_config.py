import pytest

from msagen.config import ConfigError, Region, load_config


def test_defaults():
    cfg = load_config(override=None)
    assert cfg.region == Region(-60, 74, -180, 180)
    assert cfg.dem == "glo30"
    assert cfg.rule.b_low == 1000
    assert cfg.rule.threshold == 5000
    assert (cfg.rule.terrain_allowance, cfg.rule.obstacle_allowance) == (300, 100)
    assert cfg.paths.reference is None
    assert cfg.reference.table is None
    assert len(cfg.rule.defaults_m) == 8
    assert all(v == 0 for v in cfg.rule.defaults_m.values())


def _override(tmp_path, text):
    p = tmp_path / "config.toml"
    p.write_text(text, encoding="utf-8")
    return p


def test_override_replaces_only_given_keys(tmp_path):
    cfg = load_config(override=_override(tmp_path, "[region]\nsouth = -10\n"))
    assert cfg.region.south == -10
    assert cfg.region.north == 74


@pytest.mark.parametrize(
    "text",
    [
        "[region]\nsouth = 10\nnorth = 10\n",
        "[region]\nwest = 5\neast = -5\n",
        "[region]\nsouth = -60.5\n",
        "[region]\nnorth = 91\n",
    ],
)
def test_invalid_region(tmp_path, text):
    with pytest.raises(ConfigError):
        load_config(override=_override(tmp_path, text))


def test_invalid_dem(tmp_path):
    with pytest.raises(ConfigError):
        load_config(override=_override(tmp_path, 'dem = "srtm"\n'))


def test_unknown_obstacle_type(tmp_path):
    with pytest.raises(ConfigError):
        load_config(override=_override(tmp_path, "[rule.defaults_m]\nflagpole = 3\n"))


def test_reference_settings(tmp_path):
    text = '[paths]\nreference = "C:/data/ref.db"\n[reference]\ntable = "ref_grid"\n'
    cfg = load_config(override=_override(tmp_path, text))
    assert cfg.reference.table == "ref_grid"
    assert cfg.paths.reference.name == "ref.db"


def test_reference_table_must_be_a_string(tmp_path):
    with pytest.raises(ConfigError, match="reference.table"):
        load_config(override=_override(tmp_path, "[reference]\ntable = 5\n"))


@pytest.mark.parametrize(
    "text",
    [
        "[rule]\nstep = 0\n",
        "[rule]\nstep = -100\n",
        "[rule]\nstep = 150\n",
        "[rule]\nstep = 100.0\n",
        "[rule]\nfloor = -100\n",
        "[rule]\nfloor = 1050\n",
        "[rule]\nb_low = -100\n",
        "[rule]\nb_low = 1050\n",
        "[rule]\nb_high = -200\n",
        "[rule]\nb_high = 2050\n",
        "[rule]\nthreshold = -1\n",
        "[rule]\nthreshold = 5000.5\n",
        "[rule]\nthreshold = true\n",
        "[rule]\nterrain_allowance = -100\n",
        "[rule]\nterrain_allowance = 350\n",
        "[rule]\nterrain_allowance = 300.0\n",
        "[rule]\nterrain_allowance = true\n",
        "[rule]\nobstacle_allowance = -100\n",
        "[rule]\nobstacle_allowance = 150\n",
        "[rule]\nobstacle_allowance = 100.0\n",
        "[rule]\nmargin = -1\n",
        "[rule]\nmargin = 11\n",
        "[rule.defaults_m]\nmast = -1.0\n",
        "[rule.defaults_m]\nmast = nan\n",
        "[rule.defaults_m]\nmast = inf\n",
        "[rule.defaults_m]\nmast = \"tall\"\n",
        "[rule.defaults_m]\nmast = true\n",
    ],
)
def test_invalid_rule(tmp_path, text):
    with pytest.raises(ConfigError, match="rule"):
        load_config(override=_override(tmp_path, text))


def test_rule_limits_are_inclusive(tmp_path):
    text = (
        "[rule]\nstep = 200\nfloor = 0\nb_low = 0\nb_high = 0\nthreshold = 0\nmargin = 10\n"
        "terrain_allowance = 0\nobstacle_allowance = 0\n"
        "[rule.defaults_m]\nmast = 0\nchimney = 12.5\n"
    )
    rule = load_config(override=_override(tmp_path, text)).rule
    assert (rule.step, rule.floor, rule.b_low, rule.b_high, rule.threshold, rule.margin) == (
        200, 0, 0, 0, 0, 10,
    )
    assert (rule.terrain_allowance, rule.obstacle_allowance) == (0, 0)
    assert rule.defaults_m["chimney"] == 12.5 and type(rule.defaults_m["mast"]) is float
