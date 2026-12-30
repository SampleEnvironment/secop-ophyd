# mypy: disable-error-code="attr-defined"
"""End-to-end: SEC node -> secop-ophyd -> bluesky RunEngine -> TiledWriter -> tiled.

Each test runs a plan against a live frappy SEC node, streams the documents
into an in-process tiled server (SimpleTiledServer: temporary SQLite catalog
+ file storage) and reads the run back through the tiled client, comparing
what was stored against the event documents the RunEngine emitted.
"""

from collections import defaultdict

import bluesky.plan_stubs as bps
import numpy as np
import pytest
from bluesky.plans import count
from bluesky.run_engine import call_in_bluesky_event_loop
from bluesky_tiled_plugins import TiledWriter
from ophyd_async.core import soft_signal_rw
from tiled.client import from_uri
from tiled.client.utils import ClientError
from tiled.server import SimpleTiledServer

from secop_ophyd.devices import AcquisitionGoal, SECoPNodeDevice
from secop_ophyd.devices.base import TILED_MAX_NAME_LENGTH

NUM_EVENTS = 3


@pytest.fixture
def tiled_client(tmp_path):
    with SimpleTiledServer(directory=tmp_path) as server:
        yield from_uri(server.uri)


@pytest.fixture
def run_to_tiled(RE, tiled_client):  # noqa: N803
    """Run a plan with TiledWriter subscribed; return (tiled run, event data
    emitted by the RunEngine keyed by data key)."""

    def _run(plan):
        emitted: dict[str, list] = defaultdict(list)

        def collect(name, doc):
            if name == "event":
                for key, val in doc["data"].items():
                    emitted[key].append(val)

        RE.subscribe(TiledWriter(tiled_client))
        RE.subscribe(collect)
        (uid,) = RE(plan)
        return tiled_client[uid], emitted

    return _run


def assert_stored_matches_emitted(primary, emitted: dict[str, list]) -> dict:
    """Read every data key back from tiled (each is its own array node) and
    compare it, event by event, with what the RunEngine emitted."""
    missing = set(emitted) - set(primary)
    assert not missing, f"data keys missing in tiled: {missing}"

    stored: dict[str, np.ndarray] = {}
    for key, values in emitted.items():
        stored[key] = primary[key].read()
        assert len(stored[key]) == len(values) == NUM_EVENTS, key
        for stored_val, emitted_val in zip(stored[key], values):
            np.testing.assert_array_equal(
                stored_val, np.asarray(emitted_val), err_msg=key
            )

    return stored


async def _named_signal(length: int):
    signal = soft_signal_rw(float, 1.0, name="x" * length)
    await signal.connect()
    return signal


def test_tiled_max_name_length(run_to_tiled):
    """TILED_MAX_NAME_LENGTH is the longest data key that tiled stores."""
    signal = call_in_bluesky_event_loop(_named_signal(TILED_MAX_NAME_LENGTH))
    run, emitted = run_to_tiled(count([signal], num=NUM_EVENTS))
    assert_stored_matches_emitted(run["primary"], emitted)


def test_tiled_rejects_longer_name(run_to_tiled):
    signal = call_in_bluesky_event_loop(_named_signal(TILED_MAX_NAME_LENGTH + 1))
    with pytest.raises(ClientError, match="Invalid SQL identifier"):
        run_to_tiled(count([signal], num=NUM_EVENTS))


def test_tiled_composite_parameters(
    nested_node: SECoPNodeDevice, run_to_tiled  # noqa: N803
):
    """Struct/tuple parameters are split into atomic member signals; every
    member must land in tiled as its own column with a proper dtype."""
    # tiled stores every data key as an SQL column, whose name must
    # not be longer than TILED_MAX_NAME_LENGTH -- the default node name
    # (equipment id) is too long for that
    nested_node.set_name("nest")

    modules = [
        nested_node.ophy_struct,  # StructOf value/target -> value_x, ...
        nested_node.struct_of_arrays,  # StructOf of ArrayOf members
        nested_node.nd_arr,  # 2D ArrayOf(ArrayOf(int))
        nested_node.str_test,
    ]

    run, emitted = run_to_tiled(count(modules, num=NUM_EVENTS))

    assert run.metadata["stop"]["exit_status"] == "success"
    primary = run["primary"]
    stored = assert_stored_matches_emitted(primary, emitted)

    # struct members are plain scalar columns
    for member in ("x", "y", "z"):
        assert stored[f"nest-ophy_struct-value_{member}"].dtype == np.float64
    assert stored["nest-ophy_struct-value_color"].dtype.kind == "U"

    # array members are stored as typed (time, 5) arrays. Note: read them per
    # key -- run["primary"].read() (the xarray view) renders these small
    # inline arrays as strings, although the stored data is numeric
    for key, kind in (
        ("nest-struct_of_arrays-value_ints", "i"),
        ("nest-struct_of_arrays-value_floats", "f"),
        ("nest-struct_of_arrays-value_strings", "U"),
    ):
        assert stored[key].dtype.kind == kind, key
        assert stored[key].shape == (NUM_EVENTS, 5), key

    assert stored["nest-nd_arr-value"].dtype.kind == "i"
    assert stored["nest-nd_arr-value"].shape == (NUM_EVENTS, 5, 5)

    # the composite parent itself is not a data key -- only its members
    assert "nest-ophy_struct-value" not in primary


def test_tiled_drivable_with_config(cryo_node: SECoPNodeDevice, run_to_tiled):
    """A Drivable: readback in the data table, configuration (including the
    split status_0/status_1 signals) in the stream's configuration metadata."""
    cryo_node.set_name("cryo")
    cryo = cryo_node.cryo

    run, emitted = run_to_tiled(count([cryo], num=NUM_EVENTS))

    assert run.metadata["stop"]["exit_status"] == "success"
    primary = run["primary"]
    stored = assert_stored_matches_emitted(primary, emitted)
    assert stored[cryo.name].dtype == np.float64

    config = primary.metadata["configuration"][cryo.name]
    cfg_data = config["data"]
    assert isinstance(cfg_data[cryo.status_0.name], str)
    assert isinstance(cfg_data[cryo.status_1.name], str)
    # configuration values stored in tiled match the device
    for key, desc in config["data_keys"].items():
        assert key in cfg_data
        assert desc["dtype"] in ("number", "integer", "string", "boolean", "array")


# --- arrays of variable length ---------------------------------------------

# numbers and booleans whose innermost dimension is variable: ragged in tiled
RAGGED_ARRAYS = {
    "arr_int": [None],
    "arr_float": [None],
    "arr_bool": [None],
    "arr_columns": [3, None],
    "arr_uneven": [3, None],
}


@pytest.mark.parametrize("lengths", [(2, 5, 3), (2, 0, 20), (0, 0, 0)])
def test_tiled_arrays_of_variable_length(
    nested_node: SECoPNodeDevice, run_to_tiled, lengths
):
    """Arrays with minlen != maxlen, of another length at every event (also
    empty, also more than TiledWriter's MAX_ARRAY_SIZE): those of numbers are
    declared with a None dimension and stored as ragged arrays, the others
    are stored too."""
    nested_node.set_name("nest")
    arrays = nested_node.variable_arrays
    others = [arrays.arr_string, arrays.arr_rows]
    signals = [getattr(arrays, name) for name in RAGGED_ARRAYS] + others

    def plan():
        yield from bps.open_run()
        for length in lengths:
            yield from bps.mv(arrays.length, length)
            yield from bps.trigger_and_read(signals)
        yield from bps.close_run()

    run, emitted = run_to_tiled(plan())

    assert run.metadata["stop"]["exit_status"] == "success"
    primary = run["primary"]
    for name, shape in RAGGED_ARRAYS.items():
        key = getattr(arrays, name).name
        assert primary.metadata["data_keys"][key]["shape"] == shape, key
        assert primary[key].structure_family == "ragged", key
        stored = primary[key].read()
        assert len(stored) == len(lengths), key
        for stored_val, emitted_val in zip(stored, emitted[key]):
            expected = np.asarray(emitted_val, dtype=object).tolist()
            assert stored_val.tolist() == expected, key
        # the values do differ in length
        sizes = {np.asarray(val, dtype=object).size for val in emitted[key]}
        assert len(sizes) == len(set(lengths)) or name == "arr_uneven", key

    # a ragged array can not hold these: they keep the shape of a value
    for signal in others:
        assert None not in primary.metadata["data_keys"][signal.name]["shape"]
        assert len(primary[signal.name].read()) == len(lengths)
    if any(lengths):
        # strings are padded to the longest value of the run
        strings = primary[arrays.arr_string.name].read()
        for stored_val, emitted_val in zip(strings, emitted[arrays.arr_string.name]):
            assert list(stored_val[: len(emitted_val)]) == emitted_val
        rows = primary[arrays.arr_rows.name].read()
        for stored_val, emitted_val in zip(rows, emitted[arrays.arr_rows.name]):
            assert stored_val.tolist() == emitted_val


# --- acquisitions, end to end ----------------------------------------------

GOAL = 3

# (layout, data source) -> (module of the acquisition test node, role of the
# channel whose goal ends the cycle; None for a single-module acquisition)
ACQUISITIONS = {
    # one Acquisition module, collecting the updates of 'value'
    ("unified", "value"): ("counter", None),
    # one Acquisition module with a 'get_data' command
    ("unified", "get_data"): ("spectrum", None),
    # a controller with two channels, collecting the updates of their 'value'
    ("split", "value"): ("control", "t"),
    # a controller with a channel with a 'get_data' command
    ("split", "get_data"): ("spectrum_control", "spectrum"),
    # one Acquisition module serving its samples with 'get_data_since'
    ("unified", "get_data_since"): ("buffered_counter", None),
    # a controller with two channels serving their samples with
    # 'get_data_since': a time series, and a sample of two numbers per count
    ("split", "get_data_since"): ("buffered_control", "t"),
}


def _buffered_samples(channel, count: int) -> np.ndarray:
    """The samples a buffered channel of the test node records in a cycle of
    ``count`` counts: the count, or [count, 10 * count] for 'spectrum'."""
    counts = np.arange(1, count + 1)
    if channel.name.endswith("-spectrum"):
        return np.stack([counts, 10 * counts], axis=1)
    return counts


@pytest.fixture
def run_streams_to_tiled(RE, tiled_client):  # noqa: N803
    """Run a plan with TiledWriter subscribed; return (tiled run, data the
    RunEngine emitted as {stream: {data key: [values]}}), from events and event
    pages alike."""

    def _run(plan):
        streams: dict[str, str] = {}
        emitted: dict[str, dict[str, list]] = defaultdict(lambda: defaultdict(list))

        def collect(name, doc):
            if name == "descriptor":
                streams[doc["uid"]] = doc["name"]
            elif name == "event":
                for key, val in doc["data"].items():
                    emitted[streams[doc["descriptor"]]][key].append(val)
            elif name == "event_page":
                for key, vals in doc["data"].items():
                    emitted[streams[doc["descriptor"]]][key].extend(vals)

        RE.subscribe(TiledWriter(tiled_client))
        RE.subscribe(collect)
        (uid,) = RE(plan)
        return tiled_client[uid], emitted

    return _run


def _fly(det, goal):
    yield from bps.open_run()
    yield from bps.stage(det)
    yield from bps.prepare(det, goal, wait=True)
    yield from bps.kickoff(det, wait=True)
    yield from bps.complete(det, wait=True)
    yield from bps.collect(det)
    yield from bps.unstage(det)
    yield from bps.close_run()


def _step(det, goal):
    yield from bps.prepare(det, goal, wait=True)
    yield from count([det], num=NUM_EVENTS)


def _read_back(run, emitted: dict[str, dict[str, list]]) -> dict[str, dict]:
    """Read every emitted data key back from tiled and compare it, value by
    value, with what the RunEngine emitted."""
    stored: dict[str, dict] = {}
    for stream, keys in emitted.items():
        assert stream in run, f"stream {stream} missing in tiled"
        stored[stream] = {}
        for key, values in keys.items():
            data = stored[stream][key] = run[stream][key].read()
            assert len(data) == len(values), key
            for stored_val, emitted_val in zip(data, values):
                np.testing.assert_array_equal(
                    stored_val, np.asarray(emitted_val), err_msg=key
                )
    return stored


def _assert_counts(values) -> None:
    """The updates of 'value' of one cycle: 1, 2, ..., GOAL, after the reset
    to 0 at 'go' (only sent if the previous cycle did not end at 0 too)."""
    values = list(values)
    if values[:1] == [0]:
        values = values[1:]
    assert values == list(range(1, GOAL + 1))


@pytest.mark.parametrize("mode", ["step", "fly"])
@pytest.mark.parametrize("layout, source", list(ACQUISITIONS))
def test_tiled_acquisition(
    RE,  # noqa: N803
    acquisition_node: SECoPNodeDevice,
    run_streams_to_tiled,
    layout,
    source,
    mode,
):
    """An acquisition of GOAL counts -- a single module, or a controller with
    its channels -- run step by step (trigger/read) or as a flyer
    (kickoff/complete/collect): its data lands in tiled and reads back the
    same."""
    module, role = ACQUISITIONS[layout, source]
    det = getattr(acquisition_node, module)
    goal = AcquisitionGoal(goal=GOAL, enable=True)
    prepare_value: AcquisitionGoal | dict[str, AcquisitionGoal]
    if role is None:
        channels = [det]
        goal_channel = det
        prepare_value = goal
    else:
        channels = list(det.channels.values())
        goal_channel = det.channels[role]
        prepare_value = {role: goal}
    plan = _step(det, prepare_value) if mode == "step" else _fly(det, prepare_value)

    try:
        run, emitted = run_streams_to_tiled(plan)
    finally:
        RE(bps.mv(goal_channel.goal_enable, False))

    assert run.metadata["stop"]["exit_status"] == "success"
    stored = _read_back(run, emitted)
    spectrum = np.full(4, GOAL)

    if mode == "step":
        # one event per cycle: the final value (and spectrum) of each channel
        assert set(stored) == {"primary"}
        primary = stored["primary"]
        for channel in channels:
            get_data_key = f"{channel.name}-get_data"
            np.testing.assert_array_equal(
                primary[channel.value.name], [GOAL] * NUM_EVENTS
            )
            if source == "get_data":
                np.testing.assert_array_equal(
                    primary[get_data_key], [spectrum] * NUM_EVENTS
                )
            elif source == "get_data_since":
                # all samples of the cycle, as one array per event
                np.testing.assert_array_equal(
                    primary[get_data_key],
                    [_buffered_samples(channel, GOAL)] * NUM_EVENTS,
                )
            else:
                assert get_data_key not in primary
    else:
        # a stream per channel, named after the channel
        assert set(stored) == {channel.name for channel in channels}
        for channel in channels:
            collected = stored[channel.name]
            get_data_key = f"{channel.name}-get_data"
            if source == "get_data":
                # the result of 'get_data' at the end of the cycle
                assert set(collected) == {get_data_key}
                np.testing.assert_array_equal(collected[get_data_key], [spectrum])
            elif source == "get_data_since":
                # one event per sample
                assert set(collected) == {get_data_key}
                np.testing.assert_array_equal(
                    collected[get_data_key], _buffered_samples(channel, GOAL)
                )
            else:
                # every update of 'value' during the cycle
                assert set(collected) == {channel.value.name}
                _assert_counts(collected[channel.value.name])


def _keep_samples(channel, keep: int, monkeypatch) -> None:
    """Let ``channel`` serve only the first ``keep`` samples of each
    acquisition with 'get_data_since', while the others serve all of theirs:
    a channel with fewer samples than the others of its controller, as the
    waveform channels of nodebook's potentiostat."""
    fetch = channel._fetch_since

    async def fetch_kept(start):
        reply, timestamp = await fetch(start)
        total = min(int(reply["total"]), keep)
        start = min(start, total)
        data = np.asarray(reply["data"])[: total - start]
        return {**reply, "start": start, "total": total, "data": data}, timestamp

    monkeypatch.setattr(channel, "_fetch_since", fetch_kept)


@pytest.mark.parametrize("keep", [0, 3])
def test_tiled_buffered_channels_of_different_lengths(
    RE,  # noqa: N803
    acquisition_node: SECoPNodeDevice,
    run_streams_to_tiled,
    monkeypatch,
    keep,
):
    """A controller whose channels record different numbers of samples, one
    of them maybe none, collected in several pages while it runs: each
    channel's stream lands in tiled with all of its samples."""
    control = acquisition_node.buffered_control
    t, spectrum = control.t, control.spectrum
    _keep_samples(spectrum, keep, monkeypatch)
    # slow enough for several pages while it runs, also on a loaded machine
    # where each write to tiled takes long
    counts, tick = 60, 0.05

    def plan():
        yield from bps.mv(control.limit, counts, control.tick, tick)
        yield from bps.open_run()
        yield from bps.stage(control)
        yield from bps.prepare(control, None, wait=True)
        yield from bps.kickoff(control, wait=True)
        yield from bps.collect_while_completing([control], [control], flush_period=0.05)
        yield from bps.unstage(control)
        yield from bps.close_run()

    # stream name of each event page
    descriptors: dict[str, str] = {}
    pages: list[str] = []

    def note_pages(name, doc):
        if name == "descriptor":
            descriptors[doc["uid"]] = doc["name"]
        elif name == "event_page":
            pages.append(descriptors[doc["descriptor"]])

    RE.subscribe(note_pages)
    try:
        run, emitted = run_streams_to_tiled(plan())
    finally:
        # the node's defaults, which the other tests expect
        RE(bps.mv(control.limit, 5, control.tick, 0.01))

    assert run.metadata["stop"]["exit_status"] == "success"
    assert pages.count(t.name) > 1
    stored = _read_back(run, emitted)

    # every sample of 't', not cut to the fewer of 'spectrum'
    np.testing.assert_array_equal(
        stored[t.name][f"{t.name}-get_data"], _buffered_samples(t, counts)
    )
    if keep:
        np.testing.assert_array_equal(
            stored[spectrum.name][f"{spectrum.name}-get_data"],
            _buffered_samples(spectrum, keep),
        )
    else:
        # a stream without events: declared, but holding no data
        assert spectrum.name not in emitted
        assert list(run[spectrum.name]) == []
