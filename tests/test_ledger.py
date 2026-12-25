from datetime import date

from beli_tool.ledger import Ledger
from beli_tool.models import RawPlace


def test_ledger_marks_and_dedupes():
    led = Ledger(":memory:")
    assert led.handled_ids() == set()
    led.mark_added("p1", "Lilia", "been", rating="loved")
    assert led.is_handled("p1")
    assert "p1" in led.handled_ids()


def test_ledger_dismiss_counts_as_handled():
    led = Ledger(":memory:")
    led.mark_dismissed("p2", "Somewhere", "want_to_try")
    assert led.is_handled("p2")


def test_ledger_reinsert_is_idempotent():
    led = Ledger(":memory:")
    led.mark_added("p1", "Lilia", "been", "loved")
    led.mark_added("p1", "Lilia", "been", "fine")
    assert len(led.handled_ids()) == 1


def test_ledger_upsert_updates_rating():
    led = Ledger(":memory:")
    led.mark_added("p1", "Lilia", "been", "loved")
    led.mark_added("p1", "Lilia", "been", "fine")
    row = led.conn.execute("SELECT rating FROM handled WHERE place_id = 'p1'").fetchone()
    assert row[0] == "fine"


def test_want_to_try_does_not_block_a_later_visit():
    # Save it, go, rank it: the whole point. "Added" to Want to Try used to hide
    # the place for good.
    led = Ledger(":memory:")
    led.mark_added("p1", "Lilia", "want_to_try")
    assert "p1" in led.handled_ids() and "p1" not in led.handled_ids("been")
    led.mark_added("p1", "Lilia", "been")
    assert "p1" in led.handled_ids("been")


def test_undo_forgets():
    led = Ledger(":memory:")
    led.mark_dismissed("p1", "Lilia", "been")
    led.undo("p1")
    assert not led.is_handled("p1")


def _save(name, exported):
    return RawPlace(source="maps", name=name, source_list="Want to go", exported=exported)


def test_saves_are_dated_by_which_export_they_first_appear_in():
    led = Ledger(":memory:")
    march, may, june = date(2026, 3, 1), date(2026, 5, 1), date(2026, 6, 1)
    first = [_save("Lilia", march)]
    led.date_saves(first)
    assert first[0].saved_to is None  # baseline: could be from any time before

    second = [_save("Lilia", may), _save("Dhamaka", may)]
    led.date_saves(second)
    assert second[0].saved_to is None
    assert (second[1].saved_from, second[1].saved_to) == (march, may)

    third = [_save("Dhamaka", june)]  # still dated by its first appearance
    led.date_saves(third)
    assert (third[0].saved_from, third[0].saved_to) == (march, may)
