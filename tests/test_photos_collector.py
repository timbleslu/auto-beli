from datetime import datetime, timedelta
from beli_tool.clustering import PhotoPoint
from beli_tool.food import SURE, FoodCheck
from beli_tool.photos_collector import collect_photos


class StubSource:
    def __init__(self, pts):
        self._pts = pts

    def points(self, since=None):
        return self._pts


def test_collect_photos_makes_one_rawplace_per_cluster():
    src = StubSource([
        PhotoPoint("a", 40.7184, -73.9568, datetime(2026, 4, 12, 19, 0)),
        PhotoPoint("b", 40.7184, -73.9569, datetime(2026, 4, 12, 19, 10)),
        PhotoPoint("c", 40.7220, -73.9876, datetime(2026, 3, 3, 13, 0)),
    ])
    raws = collect_photos(src)
    assert len(raws) == 2
    assert all(r.source == "photos" for r in raws)
    dinner = [r for r in raws if r.photo_count == 2][0]
    assert dinner.visit_date.isoformat() == "2026-04-12"
    assert dinner.photo_ref == "a"  # representative = earliest
    assert dinner.photo_refs == ["a", "b"]  # full gallery, chronological


WHEN = datetime(2026, 4, 12, 19, 0)


def _points(**food):
    return [PhotoPoint(i, 40.7, -73.9, WHEN + timedelta(minutes=n), f) for n, (i, f) in enumerate(food.items())]


def _found(points, **kw):
    return [r.photo_refs for r in collect_photos(StubSource(points), **kw)]


def test_only_pictures_of_food_are_on_a_card():
    points = _points(friends=False, dish=True, street=False, new=None)
    assert _found(points) == [["dish", "new"]]  # not labelled yet: it could be
    assert _found(points, dropped={"new"}) == [["dish"]]
    assert _found(_points(friends=False, street=False)) == [["friends", "street"]]  # the labels can't be read


def test_what_the_labels_call_food_has_to_look_like_it_too():
    looks = {"dish": 0.98, "receipt": 0.03, "new": 0.9}
    seen = []

    def look(path):
        seen.append(path)
        return looks[path]

    check = FoodCheck(lambda photo: None if photo == "cloud" else photo, look=look)
    points = _points(dish=True, friends=False, receipt=True, new=None, cloud=True)
    assert _found(points, sure=check.sure) == [["dish", "new", "cloud"]]  # nothing to look at: the label decides
    assert sorted(seen) == ["dish", "new", "receipt"]
    assert _found(points, sure=check.sure) == [["dish", "new", "cloud"]] and len(seen) == 3  # looks once


def test_a_picture_that_cannot_be_read_does_not_stop_the_scan(tmp_path):
    def look(path):
        if path == "broken":
            raise OSError
        return SURE

    check = FoodCheck(lambda photo: photo, tmp_path / "food.sqlite", look)
    assert check.sure(_points(broken=False, dish=True)) == {"dish"}
    assert FoodCheck(lambda photo: photo, tmp_path / "food.sqlite", lambda path: 0).scores(["dish"]) == {"dish": SURE}


def test_a_spot_photographed_all_the_time_is_home_whatever_is_in_the_photos():
    selfies = [PhotoPoint(f"s{n}", 40.7, -73.9, WHEN - timedelta(days=n), False) for n in range(1, 16)]
    [meal] = collect_photos(StubSource([*selfies, *_points(dish=True)]))
    assert meal.photo_refs == ["dish"] and meal.home


def test_one_good_position_beats_several_bad_ones():
    good = PhotoPoint("a", 40.7, -73.9, WHEN, True, accuracy=5)
    bad = [PhotoPoint(f"b{n}", 40.7004, -73.9, WHEN, True, accuracy=100) for n in range(5)]
    [meal] = collect_photos(StubSource([good, *bad]))
    assert abs(meal.lat - 40.7) < 0.00001 and meal.accuracy == 5
