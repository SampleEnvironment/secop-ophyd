# mypy: disable-error-code="attr-defined"
"""SECoP "Acquisition" modules (and the legacy "Triggerable"): one cycle per
trigger(), flying with prepare/kickoff/complete, and collecting the updates of
'value' (or the result of 'get_data') of a fly scan."""

import asyncio
import logging

import bluesky.plan_stubs as bps
import numpy as np
import pytest
from bluesky.plans import count
from bluesky.protocols import EventPageCollectable, Flyable, Pausable, Preparable
from ophyd_async.core import Device, TriggerableCommand, set_mock_value

from secop_ophyd.AsyncFrappyClient import AsyncSecopClient
from secop_ophyd.codegen import GenNodeCode
from secop_ophyd.devices import (
    AcquisitionGoal,
    SECoPAcquisitionChannelDevice,
    SECoPAcquisitionControllerDevice,
    SECoPAcquisitionDevice,
    SECoPNodeDevice,
    SECoPTriggerableDevice,
)
from secop_ophyd.devices.acquisition.channel import _ChunkReader, _ReadingBuffer
from secop_ophyd.devices.connector import channel_attr_name
from secop_ophyd.devices.readable import IDLE, _status_code
from tests.util import import_generated

# defaults of the test node's FastAcquisition modules
LIMIT = 5


def _counts(values: list, last: int | None = None) -> bool:
    """Whether ``values`` are the counts of one cycle: 0 (the reset at 'go',
    only sent if the previous cycle did not end at 0 too), 1, 2, ..."""
    first = 0 if values[:1] == [0] else 1
    expected = list(range(first, (values[-1] if last is None else last) + 1))
    return values == expected


async def _status_code_of(dev) -> int:
    return _status_code(dev.status_0, await dev.status_0.get_value(cached=False))


async def _reset(dev) -> None:
    await dev.stop()
    await dev.fail.set(False)
    await dev.goal_enable.set(False)
    await dev.limit.set(LIMIT)
    await dev.tick.set(0.01)


@pytest.fixture
async def counter(acquisition_node_no_re: SECoPNodeDevice):
    counter: SECoPAcquisitionDevice = acquisition_node_no_re.counter
    await _reset(counter)
    yield counter
    # leave the shared node at rest for the next test
    await _reset(counter)


@pytest.fixture
async def spectrum(acquisition_node_no_re: SECoPNodeDevice):
    spectrum: SECoPAcquisitionDevice = acquisition_node_no_re.spectrum
    await _reset(spectrum)
    yield spectrum
    await _reset(spectrum)


async def _fly(dev, goal: AcquisitionGoal | None = None) -> list[dict]:
    """prepare -> kickoff -> complete -> collect, outside a RunEngine."""
    await dev.stage()
    try:
        await dev.prepare(goal)
        await dev.kickoff()
        await asyncio.wait_for(dev.complete(), 5)
        return [page async for page in dev.collect_pages()]
    finally:
        await dev.unstage()


async def test_acquisition_interface_class(acquisition_node_no_re, motion_node_no_re):
    counter = acquisition_node_no_re.counter
    assert type(counter) is SECoPAcquisitionDevice
    assert type(acquisition_node_no_re.spectrum) is SECoPAcquisitionDevice

    # the legacy interface class "Triggerable" is an Acquisition
    assert SECoPTriggerableDevice is SECoPAcquisitionDevice
    assert type(motion_node_no_re.detector) is SECoPAcquisitionDevice

    for protocol in (Flyable, Preparable, EventPageCollectable, Pausable):
        assert isinstance(counter, protocol)

    assert isinstance(counter.go, TriggerableCommand)
    # SECoP 'prepare' must not shadow bluesky's prepare(): it gets an underscore
    assert isinstance(counter.prepare_, TriggerableCommand)
    assert not isinstance(counter.prepare, TriggerableCommand)
    # 'stop' is the device's Stoppable.stop()
    assert not isinstance(counter.stop, TriggerableCommand)


async def test_trigger_runs_one_cycle(counter: SECoPAcquisitionDevice):
    await counter.limit.set(3)

    await asyncio.wait_for(counter.trigger(), 5)

    assert await _status_code_of(counter) == IDLE
    reading = await counter.read()
    assert reading[counter.value.name]["value"] == 3


async def test_trigger_failed_cycle(counter: SECoPAcquisitionDevice):
    await counter.fail.set(True)

    with pytest.raises(RuntimeError, match="acquisition failed"):
        await asyncio.wait_for(counter.trigger(), 5)


async def test_legacy_triggerable_trigger(motion_node_no_re):
    detector = motion_node_no_re.detector
    await detector.duration.set(0.05)
    count_before = await detector.value.get_value(cached=False)

    await asyncio.wait_for(detector.trigger(), 5)

    assert await detector.value.get_value() == count_before + 1


def test_count_plan(RE, acquisition_node):  # noqa: N803
    events = []
    RE(
        count([acquisition_node.counter], num=2),
        {"event": lambda _, e: events.append(e)},
    )

    assert [event["data"]["acq-counter-value"] for event in events] == [LIMIT] * 2


async def test_fly_collects_every_update(counter: SECoPAcquisitionDevice):
    pages = await _fly(counter, AcquisitionGoal(goal=8, enable=True))

    assert await counter.goal.get_value() == 8
    (page,) = pages
    key = counter.value.name
    # every count of the cycle
    assert _counts(page["data"][key], last=8)
    timestamps = page["timestamps"][key]
    assert timestamps == sorted(timestamps)
    assert page["time"] == timestamps

    # collecting hands the data over: nothing is left
    assert [page async for page in counter.collect_pages()] == []


async def test_final_read_does_not_repeat_the_last_update(
    counter: SECoPAcquisitionDevice,
):
    # frappy stamps an unchanged value anew once its last change is older than
    # 'omit_unchanged_within' (0.1 s): the read at the end of a cycle must not
    # buffer the final value again if its update was buffered already
    counter._clear_buffers()
    counter._cycle_started(buffer=True)
    # the update of the final value, arriving before the cycle has ended
    await counter._client.get_parameter(counter._module, "value", trycache=False)
    await asyncio.sleep(0.2)
    # frappy's poller may have sent the unchanged value anew meanwhile, and
    # buffering takes that as an update: count only what the end adds
    buffer = counter._buffers[counter.value.name]
    buffered = len(buffer)
    assert buffered >= 1
    await counter._cycle_ended()

    assert len(buffer) == buffered


async def test_fly_describe_collect(counter: SECoPAcquisitionDevice):
    description = await counter.describe_collect()

    assert list(description) == [counter.name]
    assert description[counter.name] == await counter.value.describe()


async def test_fly_collect_while_running(counter: SECoPAcquisitionDevice):
    await counter.limit.set(30)
    await counter.stage()
    try:
        await counter.prepare(None)
        await counter.kickoff()
        await asyncio.sleep(0.1)
        early = [page async for page in counter.collect_pages()]
        await asyncio.wait_for(counter.complete(), 5)
        late = [page async for page in counter.collect_pages()]
    finally:
        await counter.unstage()

    key = counter.value.name
    values = [v for page in early + late for v in page["data"][key]]
    assert early and late
    assert _counts(values, last=30)


async def test_fly_stop(counter: SECoPAcquisitionDevice):
    await counter.limit.set(1000)
    await counter.stage()
    try:
        await counter.prepare(None)
        await counter.kickoff()
        await asyncio.sleep(0.05)
        await counter.stop()
        await asyncio.wait_for(counter.complete(), 5)
        (page,) = [page async for page in counter.collect_pages()]
    finally:
        await counter.unstage()

    values = page["data"][counter.value.name]
    assert 0 < values[-1] < 1000
    assert _counts(values)


async def test_fly_needs_prepare(counter: SECoPAcquisitionDevice):
    await counter.stage()
    try:
        with pytest.raises(RuntimeError, match="prepare"):
            await counter.kickoff()
    finally:
        await counter.unstage()


async def test_unstage_stops_running_cycle(counter: SECoPAcquisitionDevice):
    await counter.limit.set(1000)
    await counter.stage()
    await counter.prepare(None)
    await counter.kickoff()

    await counter.unstage()

    assert await _status_code_of(counter) == IDLE
    assert (await counter.status_1.get_value(cached=False)) == "stopped"


async def test_pause_stops_running_cycle(counter: SECoPAcquisitionDevice):
    await counter.limit.set(1000)
    status = counter.trigger()
    await asyncio.sleep(0.05)

    await counter.pause()
    await asyncio.wait_for(status, 5)
    await counter.resume()

    assert (await counter.status_1.get_value(cached=False)) == "stopped"


async def test_pause_leaves_other_cycles_alone(counter: SECoPAcquisitionDevice):
    # a cycle this device did not start is not stopped
    await counter.limit.set(1000)
    await counter.go.execute()

    await counter.pause()

    assert (await counter.status_1.get_value(cached=False)) == "acquiring"


async def test_prepare_errors(counter: SECoPAcquisitionDevice, motion_node_no_re):
    # the legacy Triggerable has neither goal nor goal_enable
    detector = motion_node_no_re.detector
    with pytest.raises(ValueError, match="no writable 'goal'"):
        await detector.prepare(AcquisitionGoal(goal=1))
    with pytest.raises(ValueError, match="no writable 'goal_enable'"):
        await detector.prepare(AcquisitionGoal(enable=False))

    # an always active goal needs no goal_enable
    await detector.prepare(AcquisitionGoal(enable=True))


async def test_fly_get_data(spectrum: SECoPAcquisitionDevice):
    pages = await _fly(spectrum, AcquisitionGoal(goal=3, enable=True))

    key = f"{spectrum.name}-get_data"
    (page,) = pages
    (data,) = page["data"][key]
    np.testing.assert_array_equal(data, [3, 3, 3, 3])

    # the command itself returns a numpy array, like a parameter
    result = await spectrum.get_data.execute()
    assert isinstance(result, np.ndarray)
    np.testing.assert_array_equal(result, [3, 3, 3, 3])
    # with get_data, nothing is buffered
    assert all(len(buffer) == 0 for buffer in spectrum._buffers.values())

    # the result of a cycle is handed over once
    assert [page async for page in spectrum.collect_pages()] == []

    description = await spectrum.describe_collect()
    datakey = description[spectrum.name][key]
    assert datakey["shape"] == [4]
    assert datakey["dtype"] == "array"
    assert datakey["source"].endswith(":spectrum:get_data")


def test_fly_plan(RE, acquisition_node):  # noqa: N803
    counter = acquisition_node.counter
    docs: dict[str, list] = {"descriptor": [], "event_page": []}

    def fly():
        yield from bps.open_run()
        yield from bps.stage(counter)
        yield from bps.prepare(counter, AcquisitionGoal(goal=4, enable=True), wait=True)
        yield from bps.kickoff(counter, wait=True)
        yield from bps.complete(counter, wait=True)
        yield from bps.collect(counter)
        yield from bps.unstage(counter)
        yield from bps.close_run()

    try:
        RE(fly(), lambda name, doc: docs.setdefault(name, []).append(doc))
    finally:
        RE(bps.mv(counter.goal_enable, False))

    (descriptor,) = docs["descriptor"]
    assert descriptor["name"] == "acq-counter"
    (page,) = docs["event_page"]
    assert _counts(page["data"]["acq-counter-value"], last=4)


@pytest.fixture
async def control(acquisition_node_no_re: SECoPNodeDevice):
    control: SECoPAcquisitionControllerDevice = acquisition_node_no_re.control
    await _reset_controller(control)
    yield control
    await _reset_controller(control)


async def _reset_controller(control) -> None:
    await control.stop()
    await control.fail.set(False)
    await control.limit.set(LIMIT)
    for channel in control.channels.values():
        await channel.goal_enable.set(False)


async def test_controller_and_channels(acquisition_node_no_re):
    node = acquisition_node_no_re
    control = node.control
    assert type(control) is SECoPAcquisitionControllerDevice
    for protocol in (Flyable, Preparable, EventPageCollectable, Pausable):
        assert isinstance(control, protocol)

    # the channels are children of their controller, named by role
    assert set(control.channels) == {"t", "monitor"}
    assert control.channels["t"] is control.t
    assert type(control.t) is SECoPAcquisitionChannelDevice
    assert control.t._module == "timer"
    assert control.t.name == f"{node.name}-control-t"
    assert control.channels["monitor"]._module == "monitor"
    assert node.spectrum_control.channels["spectrum"]._module == "spectrum_channel"

    # ... and no module devices of the node
    children = dict(node.children())
    for channel_module in (
        "timer",
        "monitor",
        "spectrum_channel",
        "buffered_t",
        "buffered_spectrum",
    ):
        assert channel_module not in children
    # a channel of no controller stays one
    assert type(node.lone_channel) is SECoPAcquisitionChannelDevice


async def test_controller_trigger(control: SECoPAcquisitionControllerDevice):
    await control.limit.set(3)

    await asyncio.wait_for(control.trigger(), 5)

    reading = await control.read()
    assert {key: r["value"] for key, r in reading.items()} == {
        control.t.value.name: 3,
        control.monitor.value.name: 3,
    }


async def test_controller_trigger_failed(control: SECoPAcquisitionControllerDevice):
    await control.fail.set(True)

    with pytest.raises(RuntimeError, match="acquisition failed"):
        await asyncio.wait_for(control.trigger(), 5)


async def test_controller_fly(control: SECoPAcquisitionControllerDevice):
    await control.stage()
    try:
        await control.prepare({"t": AcquisitionGoal(goal=4, enable=True)})
        assert await control.t.goal.get_value() == 4
        await control.kickoff()
        await asyncio.wait_for(control.complete(), 5)
        pages = [page async for page in control.collect_pages()]
    finally:
        await control.unstage()

    description = await control.describe_collect()
    assert set(description) == {control.t.name, control.monitor.name}
    by_key = {key: values for page in pages for key, values in page["data"].items()}
    assert set(by_key) == {control.t.value.name, control.monitor.value.name}
    for values in by_key.values():
        assert _counts(values, last=4)


async def test_controller_prepare_unknown_role(
    control: SECoPAcquisitionControllerDevice,
):
    with pytest.raises(ValueError, match=r"no channels with the roles \['x'\]"):
        await control.prepare({"x": AcquisitionGoal(goal=1)})


async def test_controller_unstage_stops_running_cycle(
    control: SECoPAcquisitionControllerDevice,
):
    await control.limit.set(1000)
    await control.stage()
    await control.prepare(None)
    await control.kickoff()

    await control.unstage()

    assert (await control.status_1.get_value(cached=False)) == "stopped"


def test_channel_attr_name():
    class Controller(Device):
        def __init__(self):
            self.status = 1
            super().__init__(name="ctrl")

    controller = Controller()
    assert channel_attr_name("t", controller, set()) == "t"
    assert channel_attr_name("1st channel", controller, set()) == "_1st_channel"
    # an annotated channel keeps its name
    assert channel_attr_name("status", controller, {"status"}) == "status"
    # clashes with an attribute or a bluesky protocol method get underscores
    with pytest.warns(UserWarning, match="'status_'"):
        assert channel_attr_name("status", controller, set()) == "status_"
    with pytest.warns(UserWarning, match="'read_'"):
        assert channel_attr_name("read", controller, set()) == "read_"


async def test_generated_acquisition(acquisition_sim, tmp_path, logger):
    client = AsyncSecopClient(
        host="localhost", port=str(acquisition_sim.port), log=logger
    )
    await client.connect(3)
    try:
        description = (await client.request("describe"))[2]
    finally:
        await client.disconnect(True)

    gen_code = GenNodeCode(path=str(tmp_path), log=logger)
    gen_code.from_json_describe(description)
    gen_code.write_gen_node_class_file()
    (node_cls,) = gen_code.node_classes
    source = (tmp_path / f"{node_cls.name}.py").read_text()

    assert "(SECoPAcquisitionDevice)" in source
    # SECoP 'prepare' must not shadow bluesky's prepare()
    assert "prepare_: TriggerableCommand" in source
    # numeric array results are numpy arrays
    assert "get_data: Command[[], ndarray]" in source
    # a matrix result is a numpy array too
    buffered = source[source.index("class BufferedChannel(") :]
    assert "get_data: Command[[], ndarray]" in buffered
    assert "get_data_since: Command[[int], dict[str, Any]]" in buffered
    # a class of several modules lists the description of each
    shared = source[source.index("class FastChannel(") :]
    shared = shared[: shared.index("# Module Properties")]
    assert "Class of the modules:" in shared
    assert "- timer: time channel of 'control'" in shared
    assert "- monitor: monitor channel of 'control'" in shared
    assert "- lone_channel: channel of no controller" in shared
    # CamelCase implementation names keep their case
    assert "class FastAcquisition(SECoPAcquisitionDevice):" in source
    # the channels of a controller are its children, named by role
    assert "(SECoPAcquisitionControllerDevice)" in source
    assert 't: A[FastChannel, ChannelT("t", "timer")]' in source
    assert 'spectrum: A[SpectrumChannel, ChannelT("spectrum", "spectrum_channel")]' in (
        source
    )
    node_source = source[source.index(f"class {node_cls.name}(") :]
    assert "    timer:" not in node_source
    assert "    lone_channel: FastChannel" in node_source

    generated = getattr(import_generated(tmp_path, node_cls.name), node_cls.name)

    # mock mode: mocked modules start IDLE, so a cycle ends at once
    node = generated("localhost:1", name="acq")
    await asyncio.wait_for(node.connect(mock=True), 10)
    counter = node.counter
    await asyncio.wait_for(counter.trigger(), 5)

    await counter.stage()
    await counter.prepare(None)
    await counter.kickoff()
    for value in (1, 2, 3):
        set_mock_value(counter.value, value)
    await asyncio.wait_for(counter.complete(), 5)
    (page,) = [page async for page in counter.collect_pages()]
    await counter.unstage()
    assert page["data"]["acq-counter-value"] == [1, 2, 3]

    # a mocked controller: its channels come from the annotations
    control = node.control
    assert set(control.channels) == {"t", "monitor"}
    assert control.channels["t"] is control.t
    assert control.t._module == "timer"
    await asyncio.wait_for(control.trigger(), 5)
    await control.stage()
    await control.prepare({"t": AcquisitionGoal(goal=2, enable=True)})
    await control.kickoff()
    set_mock_value(control.t.value, 1)
    set_mock_value(control.monitor.value, 7)
    await asyncio.wait_for(control.complete(), 5)
    pages = [page async for page in control.collect_pages()]
    await control.unstage()
    assert [page["data"] for page in pages] == [
        {"acq-control-t-value": [1]},
        {"acq-control-monitor-value": [7]},
    ]

    # a real connect with the generated classes
    real = generated(acquisition_sim.uri, name="acq")
    await asyncio.wait_for(real.connect(), 10)
    try:
        assert isinstance(real.counter.prepare_, TriggerableCommand)
        await asyncio.wait_for(real.counter.trigger(), 5)
        assert real.control.channels["t"] is real.control.t
        await asyncio.wait_for(real.control.trigger(), 5)
        # a generated channel class with get_data_since reads in chunks
        buffered_counter = real.buffered_counter
        assert buffered_counter._incremental
        await asyncio.wait_for(buffered_counter.trigger(), 5)
        reading = await buffered_counter.read()
        np.testing.assert_array_equal(
            reading["acq-buffered_counter-get_data"]["value"], np.arange(1, LIMIT + 1)
        )
    finally:
        await real.counter.stop()
        await real.control.stop()
        await real.buffered_counter.stop()


def test_reading_buffer_grows():
    buffer = _ReadingBuffer(capacity=2)
    for i in range(10):
        buffer.append(float(i), 100.0 + i)

    assert len(buffer) == 10
    assert buffer.last_timestamp == 109.0
    values, timestamps = buffer.take(4)
    assert values == [0.0, 1.0, 2.0, 3.0]
    assert timestamps == [100.0, 101.0, 102.0, 103.0]
    values, _ = buffer.take(100)
    assert values == [4.0, 5.0, 6.0, 7.0, 8.0, 9.0]
    assert len(buffer) == 0 and buffer.last_timestamp is None


def test_reading_buffer_arrays():
    buffer = _ReadingBuffer(capacity=1)
    for i in range(3):
        buffer.append(np.full(3, i), float(i))

    values, _ = buffer.take(3)
    assert [v.tolist() for v in values] == [[0, 0, 0], [1, 1, 1], [2, 2, 2]]
    assert all(isinstance(v, np.ndarray) for v in values)


def test_reading_buffer_falls_back_to_a_list():
    # a value that does not fit the array of the first: an array of another
    # length, or a float after ints
    buffer = _ReadingBuffer()
    buffer.append(np.zeros(2), 1.0)
    buffer.append(np.zeros(3), 2.0)
    values, _ = buffer.take(2)
    assert [len(v) for v in values] == [2, 3]

    buffer.append(1, 1.0)
    buffer.append(1.5, 2.0)
    assert buffer.take(2)[0] == [1, 1.5]

    buffer.append("IDLE", 1.0)
    buffer.append("BUSY", 2.0)
    assert buffer.take(2)[0] == ["IDLE", "BUSY"]


# --- channels that serve their samples in chunks (get_data_since) -----------


@pytest.fixture
async def buffered(acquisition_node_no_re: SECoPNodeDevice):
    control: SECoPAcquisitionControllerDevice = acquisition_node_no_re.buffered_control
    await _reset_buffered(control)
    yield control
    await _reset_buffered(control)


async def _reset_buffered(control) -> None:
    await _reset_controller(control)
    await control.tick.set(0.01)
    for channel in control.channels.values():
        await channel.max_points.set(1000)


def _spy_commands(monkeypatch, client: AsyncSecopClient) -> list[str]:
    """The commands run from now on."""
    commands: list[str] = []
    exec_command = client.exec_command

    async def spy(module, command, argument=None):
        commands.append(command)
        return await exec_command(module, command, argument)

    monkeypatch.setattr(client, "exec_command", spy)
    return commands


def _samples(pages: list, channel) -> list:
    key = f"{channel.name}-get_data"
    return [sample for page in pages for sample in page["data"].get(key, [])]


async def test_buffered_channels(buffered: SECoPAcquisitionControllerDevice):
    t, spectrum = buffered.t, buffered.spectrum
    assert t._incremental and spectrum._incremental
    assert t._module == "buffered_t"

    description = await buffered.describe_collect()

    # one event per sample: a data key of the shape of one sample
    t_key = description[t.name][f"{t.name}-get_data"]
    assert t_key["shape"] == []
    assert t_key["dtype"] == "integer"
    assert t_key["dtype_numpy"] == "<i8"
    assert t_key["source"].endswith(":buffered_t:get_data_since")
    assert t_key["units"] == "s"
    spectrum_key = description[spectrum.name][f"{spectrum.name}-get_data"]
    assert spectrum_key["shape"] == [2]
    assert spectrum_key["dtype"] == "array"
    assert spectrum_key["dtype_numpy"] == "<f8"


async def test_buffered_collect_while_running(
    buffered: SECoPAcquisitionControllerDevice, monkeypatch
):
    # slow enough that a collect catches up with the samples long before the
    # end, also on a loaded machine
    await buffered.tick.set(0.03)
    await buffered.limit.set(30)
    commands = _spy_commands(monkeypatch, buffered._client)
    await buffered.stage()
    try:
        await buffered.prepare(None)
        await buffered.kickoff()
        await asyncio.sleep(0.1)
        early = [page async for page in buffered.collect_pages()]
        await asyncio.wait_for(buffered.complete(), 5)
        late = [page async for page in buffered.collect_pages()]
    finally:
        await buffered.unstage()

    t_early, t_late = _samples(early, buffered.t), _samples(late, buffered.t)
    assert t_early and t_late
    # the pages add up to every sample, without overlap
    assert t_early + t_late == list(range(1, 31))
    spectrum = _samples(early + late, buffered.spectrum)
    assert [s.tolist() for s in spectrum] == [[i, 10 * i] for i in range(1, 31)]
    # each sample is an event, stamped with the time of its reply
    for page in early + late:
        (key,) = page["data"]
        assert len(page["timestamps"][key]) == len(page["data"][key])
        assert page["time"] == page["timestamps"][key]

    # collecting hands the samples over, and get_data is never needed
    assert [page async for page in buffered.collect_pages()] == []
    assert "get_data" not in commands
    assert "get_data_since" in commands


async def test_buffered_new_acquisition_starts_over(
    buffered: SECoPAcquisitionControllerDevice,
):
    pages = []
    await buffered.stage()
    try:
        for limit in (6, 4):
            await buffered.limit.set(limit)
            await buffered.prepare(None)
            await buffered.kickoff()
            await asyncio.wait_for(buffered.complete(), 5)
            pages.append([page async for page in buffered.collect_pages()])
    finally:
        await buffered.unstage()

    # the second acquisition is read from its own first sample on
    assert _samples(pages[0], buffered.t) == list(range(1, 7))
    assert _samples(pages[1], buffered.t) == list(range(1, 5))


async def test_buffered_complete_waits_through_hold(
    buffered: SECoPAcquisitionControllerDevice,
):
    client = buffered._client
    await buffered.tick.set(0.03)
    await buffered.limit.set(40)
    await buffered.stage()
    try:
        await buffered.prepare(None)
        await buffered.kickoff()
        await asyncio.sleep(0.1)
        await client.exec_command("buffered_control", "hold")
        complete = asyncio.ensure_future(buffered.complete())
        # held: the controller is not BUSY, but the acquisition goes on
        await asyncio.sleep(1)
        assert not complete.done()
        held = [page async for page in buffered.collect_pages()]

        await client.exec_command("buffered_control", "go")
        await asyncio.wait_for(complete, 5)
        rest = [page async for page in buffered.collect_pages()]
    finally:
        await buffered.unstage()

    t_held = _samples(held, buffered.t)
    assert 0 < len(t_held) < 40
    assert t_held + _samples(rest, buffered.t) == list(range(1, 41))


def _spy_requests(monkeypatch, client: AsyncSecopClient) -> list:
    """The requests sent from now on."""
    sent: list = []
    request = client.request

    async def spy(action, ident=None, data=None):
        sent.append((action, ident))
        return await request(action, ident, data)

    monkeypatch.setattr(client, "request", spy)
    return sent


async def test_buffered_cancelled_complete_stops_reading(
    buffered: SECoPAcquisitionControllerDevice,
):
    await buffered.limit.set(1000)
    await buffered.stage()
    try:
        await buffered.prepare(None)
        await buffered.kickoff()
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(buffered.complete(), 0.2)
        assert not buffered.t._reading and not buffered.spectrum._reading
    finally:
        await buffered.unstage()
    # the cycle still ran on the node: unstage() stopped it
    assert (await buffered.status_1.get_value(cached=False)) == "stopped"


async def test_buffered_cancelled_while_ending_the_channels(
    buffered: SECoPAcquisitionControllerDevice, monkeypatch
):
    await buffered.limit.set(1000)
    await buffered.stage()
    try:
        await buffered.prepare(None)
        await buffered.kickoff()

        async def acquired(channels):
            # delivered at the next await: the gather in _end_channels
            current = asyncio.current_task()
            assert current is not None
            current.cancel()

        monkeypatch.setattr(buffered, "_wait_until_acquired", acquired)
        sent = _spy_requests(monkeypatch, buffered._client)
        with pytest.raises(asyncio.CancelledError):
            await asyncio.ensure_future(buffered._finish_cycle())

        assert not buffered.t._reading and not buffered.spectrum._reading
        assert [page async for page in buffered.collect_pages()] == []
        assert sent == []
        monkeypatch.undo()
    finally:
        await buffered.unstage()


@pytest.mark.parametrize("error", [KeyboardInterrupt, SystemExit])
async def test_buffered_interrupt_skips_the_final_fetch(
    buffered: SECoPAcquisitionControllerDevice, monkeypatch, error
):
    await buffered.limit.set(1000)
    await buffered.stage()
    try:
        await buffered.prepare(None)
        await buffered.kickoff()

        async def acquired(channels):
            raise error()

        monkeypatch.setattr(buffered, "_wait_until_acquired", acquired)
        sent = _spy_requests(monkeypatch, buffered._client)
        finish = buffered._finish_cycle()
        # driven by hand: nothing may be awaited before the error comes out
        with pytest.raises(error):
            finish.send(None)

        assert not buffered.t._reading and not buffered.spectrum._reading
        assert sent == []
        monkeypatch.undo()
    finally:
        await buffered.unstage()


async def test_buffered_failed_request_leaves_the_cycle_to_unstage(
    buffered: SECoPAcquisitionControllerDevice, monkeypatch
):
    await buffered.limit.set(1000)
    await buffered.stage()
    try:
        await buffered.prepare(None)
        await buffered.kickoff()

        async def acquired(channels):
            # e.g. no reply while polling a held acquisition
            raise TimeoutError("no reply")

        monkeypatch.setattr(buffered, "_wait_until_acquired", acquired)
        sent = _spy_requests(monkeypatch, buffered._client)
        with pytest.raises(TimeoutError):
            await buffered.complete()

        # the node did not end the cycle: no final fetch
        assert not buffered.t._reading and not buffered.spectrum._reading
        assert sent == []
        monkeypatch.undo()
    finally:
        await buffered.unstage()
    # the cycle still ran on the node: unstage() stopped it
    assert (await buffered.status_1.get_value(cached=False)) == "stopped"


async def test_buffered_error_end_collects_the_last_samples(
    buffered: SECoPAcquisitionControllerDevice,
):
    await buffered.limit.set(30)
    await buffered.t.max_points.set(7)
    await buffered.stage()
    try:
        await buffered.prepare(None)
        await buffered.kickoff()
        with pytest.raises(RuntimeError, match="BufferFullError"):
            await asyncio.wait_for(buffered.complete(), 5)
        # complete() fetched the samples before it raised
        assert buffered.t._pending
        pages = [page async for page in buffered.collect_pages()]
    finally:
        await buffered.unstage()

    assert _samples(pages, buffered.t) == list(range(1, 8))


async def test_buffered_trigger_and_read(
    acquisition_node_no_re: SECoPNodeDevice, monkeypatch
):
    counter: SECoPAcquisitionDevice = acquisition_node_no_re.buffered_counter
    assert counter._incremental
    await _reset(counter)
    try:
        await counter.limit.set(8)
        await asyncio.wait_for(counter.trigger(), 5)
        commands = _spy_commands(monkeypatch, counter._client)

        description = await counter.describe()
        reading = await counter.read()
    finally:
        await _reset(counter)

    key = f"{counter.name}-get_data"
    # all samples, fetched in chunks
    np.testing.assert_array_equal(reading[key]["value"], np.arange(1, 9))
    # the number of samples is not fixed: it differs between acquisitions
    assert description[key]["shape"] == [None]
    # described by the matrix of a whole acquisition, not that of one chunk
    datainfo = dict(description[key])["SECOP_datainfo"]
    assert "'maxlen': [1000]" in str(datainfo)
    assert description[key]["dtype"] == "array"
    assert "get_data" not in commands
    assert commands.count("get_data_since") > 8 // 3


async def test_buffered_fly_single_module(acquisition_node_no_re: SECoPNodeDevice):
    counter: SECoPAcquisitionDevice = acquisition_node_no_re.buffered_counter
    await _reset(counter)
    try:
        pages = await _fly(counter, AcquisitionGoal(goal=5, enable=True))
    finally:
        await _reset(counter)

    assert _samples(pages, counter) == [1, 2, 3, 4, 5]


def test_buffered_collect_while_completing(RE, acquisition_node):  # noqa: N803
    control = acquisition_node.buffered_control
    docs: dict[str, list] = {"descriptor": [], "event_page": []}

    def fly():
        yield from bps.mv(control.limit, 60)
        yield from bps.open_run()
        yield from bps.stage(control)
        yield from bps.prepare(control, None, wait=True)
        yield from bps.kickoff(control, wait=True)
        yield from bps.collect_while_completing([control], [control], flush_period=0.1)
        yield from bps.unstage(control)
        yield from bps.close_run()

    try:
        RE(fly(), lambda name, doc: docs.setdefault(name, []).append(doc))
    finally:
        RE(bps.mv(control.limit, LIMIT))

    streams = {d["uid"]: d["name"] for d in docs["descriptor"]}
    assert sorted(streams.values()) == [
        "acq-buffered_control-spectrum",
        "acq-buffered_control-t",
    ]
    t_pages = [
        page
        for page in docs["event_page"]
        if streams[page["descriptor"]] == "acq-buffered_control-t"
    ]
    # several pages while running, adding up to every sample
    assert len(t_pages) > 1
    samples = [
        v for page in t_pages for v in page["data"]["acq-buffered_control-t-get_data"]
    ]
    assert samples == list(range(1, 61))


def _reply(acquisition, start, total, data, complete=False) -> dict:
    return {
        "acquisition": acquisition,
        "start": start,
        "total": total,
        "complete": complete,
        "data": np.asarray(data, dtype="<i8"),
    }


def _reader(
    replies: list[dict | Exception], calls: list[int], delay: float = 0
) -> _ChunkReader:
    """A chunk reader answering with ``replies``, in order, noting the start
    index of each request in ``calls``. A reply that is an exception is
    raised."""

    async def fetch(start):
        calls.append(start)
        reply = replies.pop(0)
        await asyncio.sleep(delay)
        if isinstance(reply, Exception):
            raise reply
        return reply, 1.0

    return _ChunkReader(fetch, beyond=1000, logger=logging.getLogger("test"))


async def _read(reader: _ChunkReader) -> list:
    chunks: list = []
    await reader.read_new(chunks)
    return [c.data.tolist() for c in chunks]


async def test_chunk_reader_skips_late_replies():
    calls: list[int] = []
    reader = _reader(
        [
            _reply(5.0, 0, 6, [1, 2, 3]),
            # the late reply to the first request, answering the second
            _reply(5.0, 0, 6, [1, 2, 3]),
            _reply(5.0, 3, 6, [4, 5, 6]),
        ],
        calls,
    )

    assert await _read(reader) == [[1, 2, 3], [4, 5, 6]]
    assert calls == [0, 3, 3]
    assert reader.position == 6


async def test_chunk_reader_skips_late_replies_of_older_acquisitions():
    calls: list[int] = []
    reader = _reader(
        [
            _reply(5.0, 0, 3, [1, 2, 3], complete=True),
            # a new acquisition: from its first sample on
            _reply(7.0, 2, 2, []),
            _reply(7.0, 0, 2, [1, 2]),
            # a late reply of the older acquisition, whose start matches
            _reply(5.0, 2, 3, [3]),
            _reply(7.0, 2, 3, [3]),
        ],
        calls,
    )

    assert await _read(reader) == [[1, 2, 3]]
    assert await _read(reader) == [[1, 2]]
    assert await _read(reader) == [[3]]
    assert reader.acquisition == 7.0
    assert calls == [0, 3, 0, 2, 2]


async def test_chunk_reader_new_acquisition():
    calls: list[int] = []
    reader = _reader(
        [
            # before 'go': the last acquisition has ended
            _reply(5.0, 6, 6, [], complete=True),
            # 'go' has not started the new acquisition yet
            _reply(5.0, 0, 6, [1, 2, 3], complete=True),
            _reply(7.0, 0, 2, [1, 2]),
            # another acquisition started: from its first sample on
            _reply(9.0, 1, 1, []),
            _reply(9.0, 0, 1, [1]),
        ],
        calls,
    )

    await reader.expect_new()
    assert await _read(reader) == []
    assert await _read(reader) == [[1, 2]]
    assert await _read(reader) == [[1]]
    assert reader.acquisition == 9.0
    assert calls == [1000, 0, 0, 2, 0]


async def test_chunk_reader_continues_a_held_acquisition():
    calls: list[int] = []
    reader = _reader(
        [
            _reply(5.0, 0, 2, [1, 2]),
            # before 'go': the acquisition read is held, not ended
            _reply(5.0, 2, 2, []),
            _reply(5.0, 2, 3, [3], complete=True),
        ],
        calls,
    )

    assert await _read(reader) == [[1, 2]]
    await reader.expect_new()
    # 'go' continues it: from the sample read last on
    assert await _read(reader) == [[3]]
    assert calls == [0, 1000, 2]


async def test_chunk_reader_after_node_restart():
    # a restarted node reports the id 0 until its first acquisition
    calls: list[int] = []
    reader = _reader(
        [
            _reply(5.0, 0, 2, [1, 2], complete=True),
            _reply(0.0, 0, 0, [], complete=True),
            _reply(0.1, 0, 1, [1]),
        ],
        calls,
    )

    assert await _read(reader) == [[1, 2]]
    await reader.expect_new()
    assert await _read(reader) == [[1]]
    assert reader.acquisition == 0.1


async def test_chunk_reader_keeps_chunks_of_a_failed_read():
    calls: list[int] = []
    reader = _reader(
        [
            _reply(5.0, 0, 9, [1, 2, 3]),
            TimeoutError("no reply"),
            _reply(5.0, 3, 9, [4, 5, 6]),
            _reply(5.0, 6, 9, [7, 8, 9]),
        ],
        calls,
    )
    chunks: list = []

    with pytest.raises(TimeoutError):
        await reader.read_new(chunks)
    await reader.read_new(chunks)

    assert [c.data.tolist() for c in chunks] == [[1, 2, 3], [4, 5, 6], [7, 8, 9]]


async def test_chunk_reader_reads_one_at_a_time():
    # a collect and the end of complete() read at the same time: each sample
    # is read once
    calls: list[int] = []
    reader = _reader(
        [
            _reply(5.0, 0, 6, [1, 2, 3]),
            _reply(5.0, 3, 6, [4, 5, 6]),
            _reply(5.0, 6, 6, [], complete=True),
        ],
        calls,
        delay=0.01,
    )
    chunks: list = []

    await asyncio.gather(reader.read_new(chunks), reader.read_new(chunks))

    assert [c.data.tolist() for c in chunks] == [[1, 2, 3], [4, 5, 6]]
    assert calls == [0, 3, 6]


async def test_chunk_reader_empty_reply():
    reader = _reader([_reply(5.0, 0, 6, [])], [])

    with pytest.raises(RuntimeError, match="no samples"):
        await _read(reader)
