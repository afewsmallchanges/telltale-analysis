# Loop playback points (core/loop.py) and saving them with a scene.

from fractions import Fraction as F

from telltale.core import loop as loop_mod
from telltale.core.loop import Loop
from telltale.core.projects import ProjectStore


def test_parse_and_save():
    lp = loop_mod.parse({"start": "12/5", "end": "7", "on": False})
    assert lp == Loop(F(12, 5), F(7), False)
    assert loop_mod.parse(lp.to_dict()) == lp
    for bad in (None, "x", {}, {"start": "1"}, {"start": "a", "end": "2"},
                {"start": "3", "end": "3"}, {"start": "4", "end": "2"}, {"start": "1/0", "end": "2"}):
        assert loop_mod.parse(bad) is None


def test_setting_start_and_end():
    lo, hi = F(0), F(10)
    assert loop_mod.set_start(None, F(2), lo, hi) == Loop(F(2), F(10))     # ends at the end
    assert loop_mod.set_end(None, F(6), lo, hi) == Loop(F(0), F(6))       # starts at the start
    lp = Loop(F(2), F(6), on=False)
    assert loop_mod.set_start(lp, F(3), lo, hi) == Loop(F(3), F(6))       # keeps the end, turns on
    assert loop_mod.set_start(lp, F(8), lo, hi) == Loop(F(8), F(10))      # past the end: new end
    assert loop_mod.set_end(lp, F(4), lo, hi) == Loop(F(2), F(4))
    assert loop_mod.set_end(lp, F(1), lo, hi) == Loop(F(0), F(1))         # before the start
    assert loop_mod.set_start(lp, hi, lo, hi) is None                     # nothing left to loop
    assert loop_mod.set_end(lp, lo, lo, hi) is None
    assert loop_mod.whole(lo, hi) == Loop(lo, hi) and loop_mod.whole(lo, lo) is None


def test_dragging_keeps_one_frame_between():
    gap = F(1, 25)
    lp = Loop(F(2), F(6))
    assert loop_mod.move_start(lp, F(9), gap) == Loop(F(6) - gap, F(6))
    assert loop_mod.move_end(lp, F(1), gap) == Loop(F(2), F(2) + gap)
    assert loop_mod.move_start(lp, F(1), gap).start == F(1)


def test_playback():
    lp = Loop(F(2), F(6))
    assert loop_mod.play_from(lp, F(1)) == F(2)          # outside: from the start
    assert loop_mod.play_from(lp, F(4)) == F(4)          # inside: carry on
    assert loop_mod.play_from(lp, F(6)) == F(6)          # the end frame counts as inside
    assert loop_mod.play_from(Loop(F(2), F(6), on=False), F(1)) == F(1)
    assert loop_mod.play_from(None, F(1)) == F(1)
    assert not loop_mod.wraps(lp, F(5), False)
    assert loop_mod.wraps(lp, F(6), False)               # end frame shown: back to the start
    assert loop_mod.wraps(lp, F(5), True)                # the clips ended before the loop did
    assert not loop_mod.wraps(Loop(F(2), F(6), on=False), F(6), True)
    assert not loop_mod.wraps(None, F(6), True)


def test_loop_saved_with_scene(tmp_path, monkeypatch):
    monkeypatch.setenv("TELLTALE_DATA_DIR", str(tmp_path / "data"))
    store = ProjectStore()
    p = store.create("p")
    s = store.create_scene(p.id)
    s.loop = Loop(F(1, 3), F(5), on=False).to_dict()
    store.save_scene(p.id, s)
    assert loop_mod.parse(store.get_scene(p.id, s.id).loop) == Loop(F(1, 3), F(5), False)
    s.loop = {"start": "9", "end": "2"}          # unusable: dropped
    store.save_scene(p.id, s)
    assert store.get_scene(p.id, s.id).loop is None
