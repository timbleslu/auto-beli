"""Against a fake Beli server, with the response shapes beli-client documents."""
import base64
import json
import stat
import time
from datetime import date

import httpx

from beli_tool import cli
from beli_tool.beli_account import BeliAccount


def _jwt(lifetime=3600):
    body = json.dumps({"user_id": "u1", "exp": time.time() + lifetime}).encode()
    return "h." + base64.urlsafe_b64encode(body).decode().rstrip("=") + ".s"


def _place(id_, name, lat=40.7, lng=-73.9, **extra):
    return {"id": id_, "name": name, "place_id": f"g{id_}", "neighborhood": "Williamsburg",
            "city": "Brooklyn", "lat": lat, "lng": lng, **extra}


class FakeBeli:
    """Answers like Beli and records everything it was sent."""

    def __init__(self):
        self.requests = []
        self.down = False
        self.counts = {"BOOKMARKED": 3, "RANK": 1}
        self.scores = []
        self.other = {}  # (path, category) -> rows, for types other than RES
        self.saved = [
            {"id": 1, "business": _place(1, "Lilia", quick_link="https://beli.app.link/lilia"),
             "start_dt": "2026-04-09T18:30:00Z"},
            {"id": 2, "business": _place(2, "Dhamaka"), "start_dt": "2026-05-01T00:00:00Z"},
            {"id": 3, "business": _place(3, "Rezdora"), "start_dt": "2025-01-01T00:00:00Z"},
        ]
        self.ranked = [
            {"id": 9, "business": _place(3, "Rezdora"), "category": "RES", "score": 8.1,
             "visit_dates": ["2026-03-01"]},
        ]

    def __call__(self, request):
        self.requests.append(request)
        path = request.url.path
        if self.down:
            return httpx.Response(500, text="oops")
        if path == "/api/token/":
            if json.loads(request.content)["password"] != "right":
                return httpx.Response(401, json={"detail": "No active account found"})
            return httpx.Response(200, json={"access": _jwt(), "refresh": _jwt(7 * 86400)})
        if path == "/api/get-bookmark/":
            rows = self._rows(path, request, self.saved)
            return httpx.Response(200, json={"Restaurants": rows})
        if path == "/api/get-ranking/":
            rows = self._rows(path, request, self.ranked)
            return httpx.Response(200, json={"results": rows})
        if path.startswith("/api/user-scores/"):
            return httpx.Response(200, json=self.scores)
        if path.startswith("/api/user-field-count/"):
            return httpx.Response(200, json=self.counts[path.split("/")[-2]])
        if "categories" in request.url.query.decode() or "setting" in path:
            return httpx.Response(200, json={"categories": [{"code": "RES"}, {"code": "BAR"}]})
        return httpx.Response(404)


    def _rows(self, path, request, restaurants):
        code = request.url.params["category"]
        return restaurants if code == "RES" else self.other.get((path, code), [])


def _account(tmp_path, server, password="right"):
    account = BeliAccount(
        tmp_path, min_interval=0, max_retries=0,
        http_client=httpx.Client(transport=httpx.MockTransport(server)),
    )
    if password:
        account.sign_in("me@example.com", password)
    return account


def test_reads_saves_with_dates_and_what_is_already_ranked(tmp_path):
    saves, notice = _account(tmp_path, FakeBeli()).places()
    assert notice is None
    by_name = {s.raw.name: s for s in saves}
    lilia = by_name["Lilia"]
    assert lilia.raw.saved_from == lilia.raw.saved_to == date(2026, 4, 9)
    assert lilia.position == (40.7, -73.9)
    assert lilia.place.link == "https://beli.app.link/lilia"
    assert by_name["Dhamaka"].raw.saved_from == date(2026, 5, 1)  # not shifted by time zone
    # Saved once, ranked since: it's only a ranked place now.
    assert len(saves) == 3 and by_name["Rezdora"].ranked
    assert by_name["Rezdora"].raw.visits == [date(2026, 3, 1)]


def test_only_ever_reads(tmp_path):
    server = FakeBeli()
    account = _account(tmp_path, server)
    account.places()
    account.report()
    writes = [r for r in server.requests if r.method != "GET"]
    assert {r.url.path for r in writes} == {"/api/token/"}


def test_password_is_never_written_and_files_are_private(tmp_path):
    account = _account(tmp_path, FakeBeli())
    account.places()
    files = list(tmp_path.iterdir())
    assert len(files) == 2
    for f in files:
        assert "right" not in f.read_text()
        assert stat.S_IMODE(f.stat().st_mode) == 0o600
    account.sign_out()
    assert list(tmp_path.iterdir()) == []


def test_phone_numbers_are_sent_in_the_form_beli_wants(tmp_path):
    server = FakeBeli()
    account = _account(tmp_path, server, password=None)
    for typed in ("(555) 010-1234", "+44 20 7946 0000"):
        account.sign_in(typed, "right")
    sent = [json.loads(r.content)["phone_no"] for r in server.requests]
    assert sent == ["+15550101234", "+442079460000"]


def test_never_signed_in_says_how_to(tmp_path):
    account = _account(tmp_path, FakeBeli(), password=None)
    saves, notice = account.places()
    assert not account.connected and saves == [] and "beli-tool login" in notice


def test_beli_being_down_falls_back_to_the_last_lists(tmp_path):
    server = FakeBeli()
    account = _account(tmp_path, server)
    before, _ = account.places()
    server.down = True
    saves, notice = account.places()
    assert saves == before
    assert "Couldn't read your Beli lists" in notice and str(date.today()) in notice


def test_expired_session_keeps_the_lists_and_asks_to_sign_in(tmp_path):
    account = _account(tmp_path, FakeBeli())
    account.places()
    (tmp_path / "beli-session.json").write_text(
        json.dumps({"access": _jwt(-10), "refresh": _jwt(-10)})
    )
    assert not account.connected
    saves, notice = account.places()
    assert len(saves) == 3
    assert "expired" in notice and "beli-tool login" in notice


def test_report_counts_dates_and_flags_a_short_list(tmp_path):
    server = FakeBeli()
    server.counts["BOOKMARKED"] = 40
    text = _account(tmp_path, server).report()
    assert "1 ranked places, and 2 saved but not ranked yet." in text
    assert "2 saves have a date: 2026-04-09 to 2026-05-01, on 2 different days." in text
    assert "Beli counts 40 saved places but sent 3 (RES 3)." in text
    assert "Lilia" not in text  # counts only, so it's safe to share


def test_report_says_when_dates_are_useless(tmp_path):
    server = FakeBeli()
    for row in server.saved:
        row["start_dt"] = None
    assert "No usable save dates" in _account(tmp_path, server).report()


def test_sign_in_asks_again_after_a_wrong_password(tmp_path, monkeypatch, capsys):
    account = _account(tmp_path, FakeBeli(), password=None)
    passwords = iter(["wrong", "right"])
    monkeypatch.setattr("builtins.input", lambda _: "me@example.com")
    monkeypatch.setattr(cli.getpass, "getpass", lambda _: next(passwords))
    assert cli.sign_in(account) is True
    out = capsys.readouterr().out
    assert "No active account found" in out and "wrong" not in out
    assert account.connected


def test_a_place_on_two_lists_is_not_reported_missing(tmp_path):
    # Beli's totals count entries: Rezdora is saved and ranked, and ranked twice.
    server = FakeBeli()
    server.counts = {"BOOKMARKED": 3, "RANK": 2}
    server.other["/api/get-ranking/", "BAR"] = [
        {"id": 10, "business": _place(3, "Rezdora"), "category": "BAR", "visit_dates": []}
    ]
    account = _account(tmp_path, server)
    assert "Beli counts" not in account.report()
    assert account.missing == []


def test_reads_types_the_settings_leave_out(tmp_path):
    server = FakeBeli()  # settings list RES and BAR only
    server.scores = [{"business_id": 7, "value": 9.0, "category": "XYZ"}]
    server.other["/api/get-ranking/", "XYZ"] = [
        {"id": 11, "business": _place(7, "Odd One"), "category": "XYZ", "visit_dates": []}
    ]
    server.other["/api/get-bookmark/", "COF"] = [{"id": 12, "business": _place(8, "Sey Coffee")}]
    saves, _ = _account(tmp_path, server).places()
    ranked = {s.raw.name: s.ranked for s in saves}
    assert ranked["Odd One"] is True and ranked["Sey Coffee"] is False


def test_a_type_beli_rejects_does_not_break_the_read(tmp_path):
    class Picky(FakeBeli):
        def _rows(self, path, request, restaurants):
            if request.url.params["category"] not in ("RES", "BAR"):
                raise KeyError
            return super()._rows(path, request, restaurants)

        def __call__(self, request):
            try:
                return super().__call__(request)
            except KeyError:
                return httpx.Response(400, json={"detail": "bad category"})

    saves, notice = _account(tmp_path, Picky()).places()
    assert notice is None and len(saves) == 3


def test_login_does_not_ask_again_while_signed_in(tmp_path, monkeypatch, capsys):
    account = _account(tmp_path, FakeBeli())
    monkeypatch.setattr("builtins.input", lambda _: (_ for _ in ()).throw(AssertionError("asked")))
    cli.login(account)
    assert "1 ranked places" in capsys.readouterr().out


def test_trouble_with_optional_reads_does_not_cost_the_main_lists(tmp_path):
    # The extra types are guesses, so any answer to them has to be survivable.
    server = FakeBeli()
    server.scores = [{"unexpected": "shape"}]
    server.other["/api/get-ranking/", "COF"] = [{"unexpected": "shape"}]
    server.other["/api/get-bookmark/", "DES"] = [{"unexpected": "shape"}]
    saves, notice = _account(tmp_path, server).places()
    assert notice is None and len(saves) == 3


def test_a_type_only_the_scores_mention_may_be_refused(tmp_path):
    class Refuses(FakeBeli):
        def __call__(self, request):
            if request.url.params.get("category") == "ODD":
                return httpx.Response(400, json={"detail": "bad category"})
            return super().__call__(request)

    server = Refuses()
    server.scores = [{"business_id": 7, "value": 9.0, "category": "ODD"}]
    saves, notice = _account(tmp_path, server).places()
    assert notice is None and len(saves) == 3


def test_a_ranked_place_keeps_the_date_it_was_saved(tmp_path):
    server = FakeBeli()
    server.saved = [{"id": 1, "business": _place(5, "Lilia"), "start_dt": "2026-04-09T00:00:00Z"}]
    server.ranked = [{"id": 9, "business": _place(5, "Lilia"), "category": "RES", "score": 8.1, "visit_dates": []}]
    [save], _ = _account(tmp_path, server).places()
    assert save.ranked and save.raw.saved_from == date(2026, 4, 9)
