# Tags and details, and searching for them.

import pytest
from videogen import make_clip

from telltale.core.labels import Detail, dump_details, load_details, matches

CLIP = "GOPR0115.MP4 · bottom mark · Tacking · upwind hiking · Wind strength 15 kts · Water 22 °C"


@pytest.mark.parametrize("search, found", [
    ("", True),
    ("tacking 15kts", True),
    ("TACKING 15 kts", True),
    ("15kts hiking mark", True),
    ("tack 15 knots", True),
    ("wind 15k", True),             # half typed
    ("gopr01", True),
    ("gybing 15kts", False),
    ("tacking 16kts", False),
    ("tacking 5kts", False),        # not part of "15"
    ("12-18kts", True),
    ("12 to 14 kts", False),
    (">10kts <20kts", True),
    (">15.5kts", False),
    ("28km/h", True),               # 15.1 kts
    ("8 m/s", True),
    ("15km/h", False),
    ("15m", False),                 # a distance
    ("22c", True),
    ("72f", True),
    ("-22c", False),
])
def test_search(search, found):
    assert matches(search, CLIP) is found


def test_search_finds_ranges_that_include_it():
    text = "a.mp4 · Wind strength 12-16 kts"
    assert matches("15kts", text) and matches("16-20kts", text)
    assert not matches("18kts", text)


def test_values_are_tidied():
    wind = Detail("Wind strength", "speed", "kts")
    assert wind.tidy(" 15 ") == "15 kts"
    assert wind.tidy("12 - 18") == "12-18 kts"
    assert wind.tidy("28 kmh") == "28 km/h"
    assert wind.tidy("") == ""
    assert Detail("Water", "temperature", "°C").tidy("-1.5") == "-1.5 °C"
    assert Detail("Boat", "custom", "").tidy(" ILCA  7 ") == "ILCA 7"
    for bad in ("windy", "15 m", ">15", "15 15"):
        with pytest.raises(ValueError):
            wind.tidy(bad)
    assert load_details(dump_details([wind])) == [wind]


def test_label_and_rename(library, videos):
    a = library.import_clip(make_clip(videos / "a.mp4", 320, 180, "25", 10)).id
    b = library.import_clip(make_clip(videos / "b.mp4", 320, 180, "50", 10)).id
    library.label([a, b], ["tacking", "Bottom mark"], [], {"Wind": "15 kts", "Boat": "ILCA"})
    library.label([b], ["gybing"], ["tacking"], {"Boat": ""})
    assert library.get(a).tags == ["Bottom mark", "tacking"]
    assert library.get(b).tags == ["Bottom mark", "gybing"]
    assert library.get(b).details == {"Wind": "15 kts"}
    assert library.tags() == ["Bottom mark", "gybing", "tacking"]
    library.rename_details({"Wind": "Wind strength"})
    assert library.get(a).details == {"Wind strength": "15 kts", "Boat": "ILCA"}


def test_added_video_keeps_its_labels_when_imported(library, videos):
    src = make_clip(videos / "a.mp4", 640, 360, "25", 50, audio=True)
    video = library.add_video(src)
    assert (video.frame_count, video.width, video.height) == (0, 640, 360)
    assert abs(video.duration - 2) < 0.1 and video.taken_at and video.thumb_path.is_file()
    assert not video.has_frames and video.disk_bytes < 50_000
    assert library.clips() == [] and [v.id for v in library.videos()] == [video.id]

    library.label([video.id], ["tacking"], [], {"Wind": "15 kts"})
    clip = library.import_clip(src)
    assert clip.id == video.id and clip.frame_count == 50 and clip.has_frames
    assert clip.tags == ["tacking"] and clip.details == {"Wind": "15 kts"}
    assert clip.audio_path.is_file()
    assert library.add_video(src).frame_count == 50      # already imported: left alone
    assert [c.id for c in library.clips()] == [clip.id]
    library.unload_clip(clip.id)
    assert library.import_clip(src).tags == ["tacking"]  # and after unloading


def test_adding_a_bad_file_leaves_nothing_behind(library, videos):
    from telltale.core.library import ImportFailed
    bad = videos / "bad.mp4"
    bad.write_bytes(b"nope" * 99)
    with pytest.raises(ImportFailed):
        library.add_video(bad)
    assert list(library.root.iterdir()) == []
