"""The PipeWire graph reader (`pw-dump -m`), without PipeWire: arrays are fed to it as pw-dump prints them."""
from lyresbird.graph import Graph

SINK = {"id": 50, "type": "PipeWire:Interface:Node",
        "info": {"props": {"node.name": "test_sink", "object.serial": 500, "media.class": "Audio/Sink"},
                 "state": "idle"}}
CORE = {"id": 0, "type": "PipeWire:Interface:Core", "info": {"props": {"object.serial": 0}}}


def test_removals_before_the_initial_dump_do_not_make_it_ready():
    # pw-dump -m printed a removal before the initial dump (seen about once in 50 starts on a busy graph);
    # taking that as the initial graph made a recording fail with "Audio output not found".
    g = Graph()
    events = []
    g.listen(lambda e, o, t: events.append(e))
    g._apply([{"id": 128, "info": None}], 1.0)
    assert not g.ready.is_set() and g.nodes() == []
    g._apply([CORE, SINK], 1.1)
    assert g.ready.is_set()
    assert g.by_name("test_sink")["serial"] == 500
    assert events == []          # the initial dump is not reported as events
    g._apply([{"id": 50, "info": None}], 1.2)
    assert g.by_name("test_sink") is None and events == ["removed"]


def test_initial_dump_with_metadata_only_is_ready():
    g = Graph()
    g._apply([{"id": 40, "type": "PipeWire:Interface:Metadata", "props": {"metadata.name": "default"},
               "metadata": [{"subject": 0, "key": "default.audio.sink", "value": {"name": "test_sink"}}]}], 1.0)
    assert g.ready.is_set() and g.default_sink() == "test_sink"
