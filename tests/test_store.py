import threading
from datetime import date, datetime

import pytest

from engine.config import list_agents, load_agent
from engine.store import BookingError, Store

NOW = datetime(2026, 12, 23, 9, 0)  # Wednesday
WED = date(2026, 12, 23)


@pytest.fixture
def cfg():
    return load_agent("salon")


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "t.db")


def at(h, m=0, day=23):
    return datetime(2026, 12, day, h, m)


def book(store, cfg, start, service="Haircut", now=NOW):
    return store.book(cfg, "call", cfg.service(service), start, "Aisha", "0501234567", now)


def test_sample_agents_load():
    assert {a.id for a in list_agents()} == {"salon", "real-estate", "dental-demo"}


@pytest.mark.parametrize("bad", ["../run", "salon.json", "", "nope"])
def test_agent_id_cannot_escape_folder(bad):
    with pytest.raises(KeyError):
        load_agent(bad)


def test_slots_respect_hours_and_length(store, cfg):
    slots = store.free_slots(cfg, cfg.service("Haircut"), WED, NOW)
    assert slots[0] == at(10) and slots[-1] == at(19, 15)


def test_no_past_slots(store, cfg):
    assert store.free_slots(cfg, cfg.service("Haircut"), WED, at(15, 0))[0] == at(15, 15)


@pytest.mark.parametrize(
    "start", [at(9), at(19, 30), at(10, day=22), at(10, day=27), datetime(2027, 12, 1, 10)]
)
def test_rejects_bad_times(store, cfg, start):
    with pytest.raises(BookingError):
        book(store, cfg, start)
    assert store.bookings("salon") == []


def test_capacity_counts_overlap_not_total(store, cfg):
    # Two back-to-back bookings use one chair, so a second chair is still free.
    book(store, cfg, at(10))
    book(store, cfg, at(10, 45))
    book(store, cfg, at(10), "Hair colour")
    with pytest.raises(BookingError):
        book(store, cfg, at(10, 30))
    assert at(10, 30) not in store.free_slots(cfg, cfg.service("Haircut"), WED, NOW)
    assert at(12) in store.free_slots(cfg, cfg.service("Haircut"), WED, NOW)


def test_simultaneous_calls_cannot_overbook(store, cfg):
    results = []

    def attempt():
        try:
            book(store, cfg, at(11))
            results.append("ok")
        except BookingError:
            results.append("full")

    threads = [threading.Thread(target=attempt) for _ in range(12)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert results.count("ok") == cfg.capacity and len(results) == 12


def test_businesses_are_separate(store, cfg):
    book(store, cfg, at(10))
    assert store.bookings("real-estate") == []
