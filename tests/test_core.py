import os, tempfile
os.environ["DATA_DIR"] = tempfile.mkdtemp()
os.environ["HEAD_OF_OPS_EMAIL"] = "anette.liwanag@leadersbrands.ae"
os.environ["EMAIL_ADDRESS"] = "operations@leadersbrands.ae"

from tedx_agent import mailer, store, tedx, agent  # noqa: E402

SAMPLE = """<table><tr><td>Date October 23, 2026</td>
<td>Event name <a href="/tedx/events/61234">TEDxCleveland<span>Standard</span></a></td>
<td>Location <span>Cleveland</span><span>United States</span></td><td>Space avail. Yes</td><td>No</td></tr>
<tr><td>October 24, 2026</td><td><a href="/tedx/events/61235">TEDxFoo Youth<span>Youth</span></a></td>
<td><span>Austin</span><span>United States</span></td><td>No</td></tr></table>"""


def test_ops_always_cc():
    m = mailer.build_message("org@tedxfoo.com", "Hi", "Body")
    assert m["Cc"] == "Anette Liwanag <anette.liwanag@leadersbrands.ae>"
    assert "operations@leadersbrands.ae" in m["From"]
    m = mailer.build_message("org@tedxfoo.com", "Hi", "Body", cc="ANETTE.LIWANAG@leadersbrands.ae, a@b.com")
    assert m["Cc"].lower().count("anette.liwanag@leadersbrands.ae") == 1
    m = mailer.build_message("anette.liwanag@leadersbrands.ae", "Hi", "Body")
    assert m["Cc"] is None


def test_parse_list():
    evs = {e["ext_id"]: e for e in tedx.parse_list(SAMPLE)}
    e = evs["61234"]
    assert e["name"] == "TEDxCleveland" and e["type"] == "Standard"
    assert e["date"] == "2026-10-23" and e["city"] == "Cleveland" and e["country"] == "United States"
    assert evs["61235"]["type"] == "Youth" and not tedx.open_to_speakers(evs["61235"])


def test_client_memory_and_close():
    c = store.upsert_client("Jane Doe", {"book_title": "The Quiet Leader", "countries": ["United States"]})
    store.upsert_client("Jane Doe", {"topics": ["introverts"]})
    c = store.get_client("jane")
    assert c["profile"]["book_title"] == "The Quiet Leader" and c["profile"]["topics"] == ["introverts"]
    store.upsert_client("Ann Lee", {"bio": "x"})
    assert store.get_client("Jane Doe")["profile"].get("bio") is None
    o, created = store.add_opportunity(c["id"], "tedx", "61234", name="TEDxCleveland", source="ted.com")
    assert created and not store.add_opportunity(c["id"], "tedx", "61234", name="dup")[1]
    store.update_opportunity(o["id"], status="declined", note="Full lineup")
    assert store.list_opportunities(c["id"], "declined")[0]["id"] == o["id"]
    msg = agent.close_project(c["id"], "Booked TEDxFoo", "Gerald")
    assert "closed" in msg and store.get_client(c["id"])["status"] == "closed"
    assert store.get_client("Jane Doe")["profile"]["final_outcome"] == "Booked TEDxFoo"


def test_candidates_filter():
    c = store.upsert_client("Bob", {"countries": ["United States"], "min_days_ahead": 0, "months_ahead": 24})
    for ev in tedx.parse_list(SAMPLE):
        store.save_tedx_event({**ev, "date": "2099-01-01" if False else ev["date"]})
    names = [e["name"] for e in tedx.candidates_for(c)]
    assert "TEDxFoo Youth" not in names  # youth + no spaces filtered


def test_approval_once():
    aid = store.add_approval("email", {"x": 1}, "s")
    assert store.decide_approval(aid, "approved", "a") and not store.decide_approval(aid, "approved", "b")


def test_parse_json():
    assert agent.parse_json('Sure:\n[{"a": 1}]') == [{"a": 1}]
    assert agent.parse_json('{"b": [1]}') == {"b": [1]}
