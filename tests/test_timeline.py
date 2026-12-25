import json
import os
from datetime import date, datetime, timedelta, timezone

import pytest

from beli_tool.clustering import PhotoPoint
from beli_tool.models import RawPlace
from beli_tool.photos_collector import collect_photos
from beli_tool.timeline import Timeline, find_timeline

EST = timezone(timedelta(hours=-5))


def stay(start, minutes, points, kind="Unknown", level="0"):
    """What Google exports for one stay: its guess, and the path it recorded."""
    end = start + timedelta(minutes=minutes)
    span = {"startTime": start.isoformat(), "endTime": end.isoformat()}
    guess = {"probability": "0.6", "semanticType": kind, "placeID": "x", "placeLocation": "geo:41.0,-75.0"}
    return [
        {**span, "visit": {"hierarchyLevel": level, "probability": "0.8", "topCandidate": guess}},
        {**span, "timelinePath": [
            {"point": f"geo:{lat},{lon}", "durationMinutesOffsetFromStartTime": str(5 + 10 * i)}
            for i, (lat, lon) in enumerate(points)
        ]},
    ]


DINNER = datetime(2026, 3, 3, 19, 0, tzinfo=EST)
HERE = [(40.7000, -73.9000), (40.7002, -73.9000), (40.7100, -73.9000)]  # the last one is a stray


def test_goes_by_the_path_and_never_by_googles_guess():
    (s,) = Timeline(stay(DINNER, 60, HERE)).stays
    assert (s.lat, s.lon) == (40.7002, -73.9000)


@pytest.mark.parametrize("entries", [
    stay(DINNER, 10, HERE),
    stay(DINNER, 600, HERE),
    stay(DINNER, 60, HERE, kind="Home"),
    stay(DINNER, 60, HERE, kind="Work"),
    stay(DINNER, 60, HERE, level="1"),
    stay(DINNER, 60, []),  # only the guess to go on
])
def test_ignores_stays_that_say_nothing_about_a_meal(entries):
    assert Timeline(entries).stays == []


def test_where_you_were_at_a_moment():
    t = Timeline(stay(DINNER, 120, HERE[:2]))
    assert t.where(DINNER + timedelta(minutes=8))[0] == pytest.approx(40.7001)
    # Nothing recorded within ten minutes, but it's during the stay.
    assert t.where(DINNER + timedelta(minutes=90)) is not None
    assert t.where(DINNER + timedelta(hours=5)) is None


def test_a_visit_with_photos_is_not_listed_twice():
    t = Timeline(stay(DINNER, 75, HERE))
    (v,) = t.visits([])
    assert v.rough and v.visit_date == date(2026, 3, 3) and v.photo_refs == []
    assert "1 h 15 min" in v.note

    def photo(**kw):
        return RawPlace(**{"source": "photos", "lat": 40.7005, "lon": -73.9, "visit_date": v.visit_date, **kw})

    assert t.visits([photo()]) == []
    assert t.visits([photo(food=False)])  # photos of something else don't count
    assert t.visits([photo(lat=40.72)])
    assert t.visits([photo(visit_date=date(2026, 3, 4))])
    assert t.visits([], since=date(2026, 4, 1)) == []


def test_finds_the_newest_export_that_can_be_read(tmp_path):
    assert find_timeline(tmp_path, tmp_path / "missing") == (None, None)

    (tmp_path / "Timeline.json").write_text(json.dumps(stay(DINNER, 60, HERE)))
    broken = tmp_path / "Project Timeline.json"
    broken.write_text('{"tasks": []}')
    os.utime(broken, (2e9, 2e9))
    timeline, message = find_timeline(tmp_path)
    assert len(timeline.stays) == 1 and message.endswith("/Timeline.json).")

    (tmp_path / "Timeline.json").unlink()
    timeline, message = find_timeline(tmp_path)
    assert timeline is None and "Couldn't read Project Timeline.json" in message


def test_a_photos_own_position_beats_the_timeline():
    class Source:
        def points(self, since=None, locate=None):
            return [
                PhotoPoint("a", 40.7000, -73.9, DINNER, food=True),
                PhotoPoint("b", 40.7005, -73.9, DINNER, food=True, rough=True),
            ]

    (raw,) = collect_photos(Source(), locate=lambda when: None)
    assert raw.lat == 40.7000 and not raw.rough and raw.note is None
