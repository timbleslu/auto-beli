from datetime import date, datetime

from beli_tool.photos_source import OsxPhotosSource, is_food


class FakePhoto:
    def __init__(self, uuid, lat, lon, taken):
        self.uuid = uuid
        self.location = (lat, lon)
        self.date = taken


class FakeDB:
    """Records the kwargs points() passes down to osxphotos."""

    def __init__(self, photos):
        self._photos = photos
        self.seen_kwargs = None

    def photos(self, **kwargs):
        self.seen_kwargs = kwargs
        return self._photos


def _source_with(photos, **kw):
    src = OsxPhotosSource(**kw)
    db = FakeDB(photos)
    src._db = db  # skip the real library open
    return src, db


def test_since_is_pushed_down_to_osxphotos():
    # Filtering in osxphotos, not after: that's what bounds the scan.
    src, db = _source_with([])
    src.points(date(2024, 1, 1))
    assert db.seen_kwargs["from_date"] == datetime(2024, 1, 1, 0, 0)


def test_no_since_scans_whole_library():
    src, db = _source_with([])
    src.points()
    assert db.seen_kwargs == {}


def test_points_keeps_only_gps_stamped_dated_photos():
    photos = [
        FakePhoto("a", 40.0, -73.0, datetime(2026, 1, 1)),
        FakePhoto("b", None, None, datetime(2026, 1, 2)),  # no GPS
        FakePhoto("c", 41.0, -74.0, None),  # no date
    ]
    src, _ = _source_with(photos)
    assert [p.id for p in src.points()] == ["a"]


def test_progress_callback_fires_during_scan():
    photos = [FakePhoto(str(i), 40.0, -73.0, datetime(2026, 1, 1)) for i in range(1000)]
    seen = []
    src, _ = _source_with(photos, on_progress=seen.append)
    src.points()
    assert seen == [500, 1000]


def test_file_for_unknown_uuid_returns_none_without_opening_library():
    # _by_uuid is empty until points() runs; an unknown uuid must not touch osxphotos.
    src = OsxPhotosSource()
    assert src.file_for("does-not-exist") is None


def test_probe_returns_error_string_when_library_unopenable(monkeypatch):
    src = OsxPhotosSource()

    def boom():
        raise RuntimeError("Operation not permitted")

    monkeypatch.setattr(src, "_get_db", boom)
    assert "not permitted" in src.probe()


def test_probe_returns_none_when_library_opens(monkeypatch):
    src = OsxPhotosSource()
    monkeypatch.setattr(src, "_get_db", lambda: object())
    assert src.probe() is None


def test_is_food_reads_labels_word_by_word():
    assert is_food(["Outdoor", "Ice Cream"]) is True
    assert is_food(["Barn", "Sky"]) is False  # "bar" inside "barn" is not a bar
    assert is_food([]) is None  # not analysed yet: no evidence either way
    assert is_food(["Tableware", "Bar"]) is None  # perhaps a dish, perhaps a drink with friends


def test_unreadable_labels_do_not_stop_the_scan():
    class NoLabels(FakePhoto):
        @property
        def labels(self):
            raise OSError("search database missing")

    src, _ = _source_with([NoLabels("a", 40.0, -73.0, datetime(2026, 1, 1))])
    assert [p.food for p in src.points()] == [None]


def test_a_second_scan_reopens_the_library(monkeypatch):
    # osxphotos reads a snapshot, so without this Rescan can't see new photos.
    src, _ = _source_with([])
    src.points()
    fresh = FakeDB([FakePhoto("new", 40.0, -73.0, datetime(2026, 1, 1))])
    monkeypatch.setattr(src, "_get_db", lambda: src._db or fresh)
    assert [p.id for p in src.points()] == ["new"]


def test_places_food_photos_without_a_location_from_the_timeline():
    def photo(uuid, make="Apple", labels=("Food",), screenshot=False):
        p = FakePhoto(uuid, None, None, datetime(2026, 1, 2))
        p.labels = list(labels)
        p.screenshot = screenshot
        p.exif_info = type("Exif", (), {"camera_make": make})()
        return p

    photos = [
        photo("dinner"), photo("sent to me", make=None), photo("a dog", labels=("Dog",)),
        photo("screenshot", screenshot=True), FakePhoto("b", 41.0, -74.0, datetime(2026, 1, 1)),
    ]
    src, _ = _source_with(photos)
    points = src.points(locate=lambda when: (40.7, -73.9))
    assert [(p.id, p.lat, p.rough) for p in points] == [("dinner", 40.7, True), ("b", 41.0, False)]
    src, _ = _source_with(photos)
    assert [p.id for p in src.points(locate=lambda when: None)] == ["b"]


def test_each_size_of_a_photo_is_one_a_browser_can_show(tmp_path, monkeypatch):
    def file(name, size):
        (tmp_path / name).write_bytes(b"x" * size)
        return str(tmp_path / name)

    p = FakePhoto("a", 40.0, -73.0, datetime(2026, 1, 1))
    small, medium = file("small.jpeg", 1), file("medium.jpeg", 5)
    p.path_derivatives, p.path = [medium, small, file("clip.mov", 9)], file("original.heic", 50)
    src, _ = _source_with([p])
    src.points()
    assert (src.file_for("a"), src.file_for("a", "medium")) == (small, medium)

    asked = []

    def sips(command, **kw):
        asked.append(command)
        (tmp_path / command[-1]).write_bytes(b"jpeg")

    monkeypatch.setattr("beli_tool.photos_source.subprocess.run", sips)
    full = src.file_for("a", "full")
    assert full.endswith(".jpg") and full == src.file_for("a", "full") and len(asked) == 1

    p.path_edited = file("edited.jpeg", 40)
    assert src.file_for("a", "full") == p.path_edited
    p.path_edited, p.path = None, None  # the original is only in iCloud
    assert src.file_for("a", "full") == medium


def test_a_photo_that_cannot_be_converted_falls_back_to_the_biggest_copy(tmp_path):
    p = FakePhoto("a", 40.0, -73.0, datetime(2026, 1, 1))
    for name in ("copy.jpeg", "original.heic"):
        (tmp_path / name).write_bytes(b"x")
    p.path_derivatives, p.path = [str(tmp_path / "copy.jpeg")], str(tmp_path / "original.heic")
    src, _ = _source_with([p])
    src.points()
    assert src.file_for("a", "full") == p.path_derivatives[0]  # there's no sips here, or it fails on this
