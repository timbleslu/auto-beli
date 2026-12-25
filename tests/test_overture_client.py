import pyarrow as pa
import pyarrow.fs as pafs
import pyarrow.parquet as pq
import pytest

from beli_tool.overture_client import OvertureClient


def _row(id_, name, lat, lon, kinds=("food_and_drink", "restaurant"), confidence=0.9):
    return {
        "id": id_, "names": {"primary": name}, "confidence": confidence,
        "taxonomy": {"primary": kinds[-1], "hierarchy": list(kinds)},
        "addresses": [{"freeform": "567 Union Ave", "locality": "Brooklyn"}],
        "bbox": {"xmin": lon, "xmax": lon, "ymin": lat, "ymax": lat},
    }


def _publish(root, release, chunks):
    folder = root / release / "theme=places" / "type=place"
    folder.mkdir(parents=True)
    table = pa.Table.from_pylist([row for chunk in chunks for row in chunk])
    pq.write_table(table, folder / "part-0.parquet", row_group_size=len(chunks[0]))




@pytest.fixture
def world(tmp_path):
    brooklyn = [
        _row("lilia", "Lilia", 40.7175, -73.9524),
        _row("gym", "Lilia Gym", 40.7175, -73.9524, kinds=("sports_and_recreation", "gym")),
    ]
    paris = [_row("septime", "Septime", 48.8536, 2.3807), _row("clamato", "Clamato", 48.8537, 2.3808)]
    _publish(tmp_path / "data", "2026-11-18.0", [brooklyn, paris])
    return tmp_path


def _client(world, path=":memory:"):
    return OvertureClient(path, filesystem=pafs.LocalFileSystem(), root=str(world / "data"))


def _names(client, lat, lon):
    return [p["name"] for p in client.nearby_food(lat, lon)]


def test_finds_places_to_eat_near_a_photo(world):
    c = _client(world)
    c.prefetch_nearby([(40.7176, -73.9525)])
    found = c.nearby_food(40.7176, -73.9525)
    assert [p["place_id"] for p in found] == ["overture:lilia"]  # the gym is not food
    assert found[0]["formatted_address"] == "567 Union Ave, Brooklyn"
    assert found[0]["geometry"]["location"]["lat"] == pytest.approx(40.7175)
    assert _names(c, 40.7275, -73.9524) == []  # about a kilometre away


def test_downloads_only_the_areas_in_the_photos_and_only_once(world, monkeypatch):
    c = _client(world, world / "r.sqlite")
    read = []
    original = OvertureClient._read_chunk
    monkeypatch.setattr(OvertureClient, "_read_chunk", lambda self, chunk: read.append(chunk[1]) or original(self, chunk))
    c.prefetch_nearby([(40.7176, -73.9525)])
    assert read == [0] and _names(c, 48.8536, 2.3807) == []
    again = _client(world, world / "r.sqlite")
    again.prefetch_nearby([(40.7176, -73.9525), (48.8536, 2.3807)])
    assert read == [0, 1] and len(_names(again, 48.8536, 2.3807)) == 2


def test_a_place_listed_twice_shows_once(tmp_path):
    _publish(tmp_path / "data", "2026-11-18.0", [[
        _row("a", "Joe's Pizza", 40.7305, -74.0021, confidence=0.7),
        _row("b", "Joe's Pizza Broadway", 40.7306, -74.0021, confidence=0.99),
        _row("c", "John's Pizza", 40.7305, -74.0022),
        _row("d", "Maybe Pizza", 40.7305, -74.0021, confidence=0.2),
    ]])
    c = _client(tmp_path)
    c.prefetch_nearby([(40.7305, -74.0021)])
    assert _names(c, 40.7305, -74.0021) == ["Joe's Pizza Broadway", "John's Pizza"]


def test_moves_to_the_newest_release_after_a_month(world):
    c = _client(world)
    c.prefetch_nearby([(40.7176, -73.9525)])
    _publish(world / "data", "2026-12-16.0", [[_row("new", "New Place", 40.7175, -73.9524)]])
    c.prefetch_nearby([(48.8536, 2.3807)])
    assert _names(c, 40.7176, -73.9525) == ["Lilia"]
    c._db.execute("UPDATE release SET ts = datetime('now', '-40 days')")
    c._db.execute("UPDATE chunks SET loaded = 0")
    c.prefetch_nearby([(40.7176, -73.9525)])
    assert _names(c, 40.7176, -73.9525) == ["New Place"]


def test_no_internet_is_reported_and_keeps_what_is_here(world):
    c = _client(world)
    c.prefetch_nearby([(40.7176, -73.9525)])
    c._root = str(world / "gone")
    c._db.execute("UPDATE release SET ts = datetime('now', '-40 days')")
    c.prefetch_nearby([(48.8536, 2.3807)])
    assert "Couldn't download" in c.problem
    assert _names(c, 40.7176, -73.9525) == ["Lilia"]
    c.prefetch_nearby([(40.7176, -73.9525)])  # already here, so nothing's wrong
    assert c.problem is None


def test_finds_a_place_by_name_beyond_the_photos(world):
    c = _client(world)
    c.prefetch_nearby([(48.8536, 2.3807)])
    assert [p["name"] for p in c.find_food("clam", 48.86, 2.39)] == ["Clamato"]
    assert c.find_food("clam", 40.7175, -73.9524) == []  # another city
