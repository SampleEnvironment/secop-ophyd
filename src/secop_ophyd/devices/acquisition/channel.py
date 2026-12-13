"""Device for the interface class AcquisitionChannel, the buffer of the
updates it collects, and the reader of the samples a channel serves in chunks
while its acquisition runs."""

import asyncio
import logging
import time as ttime
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np
from bluesky.protocols import DataKey, PartialEventPage, Reading
from ophyd_async.core import Command, SignalR, SignalW
from ophyd_async.core._utils import Callback

from secop_ophyd.AsyncFrappyClient import AsyncSecopClient
from secop_ophyd.datatypes.matrix import is_matrix, sample_shape
from secop_ophyd.datatypes.secop_dtype import SECoPdtype, describedict_to_datakey
from secop_ophyd.devices.connector import SECoPDeviceConnector
from secop_ophyd.devices.readable import SECoPReadableDevice


class _ReadingBuffer:
    """The readings of one signal, kept in numpy arrays that double in size
    when full.

    Numeric (and bool) values of one shape go into one array, so buffering
    many updates neither allocates per update nor holds a Python object each.
    Once a value does not fit the array (another shape, or a type that cannot
    be cast to it without loss) and for all other values (strings, enums),
    the buffer holds a list instead.
    """

    def __init__(self, capacity: int = 64) -> None:
        self._capacity = capacity
        self._len = 0
        self._timestamps = np.empty(capacity)
        self._values: np.ndarray | None = None
        self._objects: list[Any] | None = None

    def __len__(self) -> int:
        return self._len

    @property
    def last_timestamp(self) -> float | None:
        return float(self._timestamps[self._len - 1]) if self._len else None

    @property
    def last_value(self) -> Any:
        """The value of the last reading; the buffer must not be empty."""
        if self._objects is not None:
            return self._objects[self._len - 1]
        assert self._values is not None
        return self._values[self._len - 1]

    def _grow(self) -> None:
        size = 2 * len(self._timestamps)
        timestamps = np.empty(size)
        timestamps[: self._len] = self._timestamps[: self._len]
        self._timestamps = timestamps
        if self._values is not None:
            values = np.empty((size, *self._values.shape[1:]), self._values.dtype)
            values[: self._len] = self._values[: self._len]
            self._values = values

    def append(self, value: Any, timestamp: float) -> None:
        if self._len == len(self._timestamps):
            self._grow()
        self._timestamps[self._len] = timestamp

        if self._objects is None:
            array = np.asarray(value)
            if self._values is None and self._len == 0 and array.dtype.kind in "biuf":
                self._values = np.empty(
                    (len(self._timestamps), *array.shape), array.dtype
                )
            if (
                self._values is not None
                and array.shape == self._values.shape[1:]
                and np.can_cast(array.dtype, self._values.dtype, "same_kind")
            ):
                self._values[self._len] = array
                self._len += 1
                return
            # does not fit (or never fitted) an array: keep a list from now on
            self._objects = (
                [] if self._values is None else list(self._values[: self._len])
            )
            self._values = None

        self._objects.append(value)
        self._len += 1

    def take(self, count: int) -> tuple[list[Any], list[float]]:
        """Remove the first ``count`` readings and return their values and
        timestamps."""
        count = min(count, self._len)
        timestamps = self._timestamps[:count].tolist()
        rest = self._len - count

        values: list[Any]
        if self._objects is not None:
            values = self._objects[:count]
            del self._objects[:count]
        elif self._values is not None:
            taken = self._values[:count]
            # scalars as Python numbers, arrays as one ndarray per reading
            values = taken.tolist() if taken.ndim == 1 else list(taken.copy())
            self._values[:rest] = self._values[count : self._len]
        else:
            values = []

        self._timestamps[:rest] = self._timestamps[count : self._len]
        self._len = rest
        return values, timestamps

    def clear(self) -> None:
        self.take(self._len)


# replies in a row that answer earlier requests, before a fetch gives up
MAX_LATE_REPLIES = 10


@dataclass(frozen=True)
class _Chunk:
    """The samples of one 'get_data_since' reply."""

    acquisition: float
    # the samples, along axis 0
    data: np.ndarray
    timestamp: float


class _ChunkReader:
    """Reads the samples of an acquisition channel with its command
    'get_data_since': each `read_new` adds the samples recorded since the
    one before, so the data can be fetched while the acquisition runs.

    ``get_data_since(start)`` returns the samples from index ``start`` on, at
    most a node-defined number of them, as::

        {"acquisition": <id>, "start": <index of the first sample>,
         "total": <samples recorded so far>, "complete": <total is final>,
         "data": <matrix of the samples>}

    The id of an acquisition is its start time; every new one gets a larger
    id. The SEC node keeps no state per client: the reader remembers the
    acquisition it reads and the index of the next sample.

    :param fetch: runs 'get_data_since' with the given start index, returns
        its result and timestamp
    :param beyond: a start index past any 'total': the reply has no samples
    """

    def __init__(
        self,
        fetch: Callable[[int], Awaitable[tuple[Mapping[str, Any], float]]],
        beyond: int,
        logger: logging.Logger,
    ) -> None:
        self._fetch = fetch
        self.beyond = beyond
        self._logger = logger
        # the acquisition read, None before its first reply
        self.acquisition: float | None = None
        # index of the next sample to fetch
        self.position = 0
        # acquisitions up to this id (or below it, if not inclusive) are older
        # than the one to read: 'go' has not started that one yet
        self._old: float | None = None
        self._old_inclusive = False
        # one read at a time: each continues where the one before stopped
        self._lock = asyncio.Lock()

    def _is_old(self, acquisition: float) -> bool:
        if self._old is None:
            return False
        if self._old_inclusive:
            return acquisition <= self._old
        return acquisition < self._old

    def _restart(self, acquisition: float | None) -> None:
        self.acquisition = acquisition
        self.position = 0

    async def _request(
        self, start: int, skip_older: bool = True
    ) -> tuple[Mapping[str, Any], float]:
        """The reply to ``get_data_since(start)``.

        SECoP replies carry no request id: after a timeout, the late reply to
        an earlier request can answer this one. Such a reply is skipped: its
        'start' is not ``min(start, total)``, or (with ``skip_older``) it is of
        an acquisition older than the one read, as ids only grow while the
        node runs.
        """
        for _ in range(MAX_LATE_REPLIES):
            reply, timestamp = await self._fetch(start)
            older = (
                skip_older
                and self.acquisition is not None
                and float(reply["acquisition"]) < self.acquisition
            )
            if reply["start"] == min(start, reply["total"]) and not older:
                return reply, timestamp
        raise RuntimeError(
            f"get_data_since({start}): {MAX_LATE_REPLIES} replies in a row "
            f"answered earlier requests"
        )

    async def probe(self) -> tuple[float, int, bool]:
        """The id of the latest acquisition, its number of samples and whether
        it has ended, without fetching samples. Any id is taken: after a
        restart, the node reports 0 until its first acquisition."""
        reply, _ = await self._request(self.beyond, skip_older=False)
        return (
            float(reply["acquisition"]),
            int(reply["total"]),
            bool(reply["complete"]),
        )

    async def expect_new(self) -> None:
        """Before 'go': read the acquisition that 'go' starts from now on.

        An acquisition that has ended is older than that one. One that has
        not (it is held) is continued by 'go': it is the one to read, from the
        sample read last if it was read before.
        """
        # not while a read is under way: it moves the position too
        async with self._lock:
            acquisition, _, complete = await self.probe()
            self._old = acquisition
            self._old_inclusive = complete
            if complete:
                self._restart(None)
            elif acquisition != self.acquisition:
                self._restart(acquisition)

    async def has_ended(self) -> bool | None:
        """Whether the acquisition to read has ended (its number of samples is
        final); None if 'go' has not started it."""
        acquisition, _, complete = await self.probe()
        if self._is_old(acquisition):
            return None
        return complete

    async def read_new(self, into: list[_Chunk]) -> None:
        """Add the samples recorded since the last call to ``into``, in
        chunks: fetches until it has caught up with the samples recorded so
        far. Each chunk is added as it arrives, so none is lost if a later
        request fails.

        Adds nothing while 'go' has not started the acquisition. A reply of
        another (newer) acquisition starts over at its first sample.
        """
        async with self._lock:
            await self._read_new(into)

    async def _read_new(self, into: list[_Chunk]) -> None:
        while True:
            reply, timestamp = await self._request(self.position)
            acquisition = float(reply["acquisition"])
            if self._is_old(acquisition):
                return
            if acquisition != self.acquisition:
                if self.acquisition is not None:
                    self._logger.warning(
                        f"A new acquisition started before the one read had "
                        f"ended: reading the new one from its start "
                        f"({self.position} samples of the old one read)"
                    )
                restarted = self.position != 0
                self._restart(acquisition)
                if restarted:
                    # the reply is for an index of the other acquisition
                    continue

            data = np.asarray(reply["data"])
            count = data.shape[0] if data.ndim else 0
            total = int(reply["total"])
            if count:
                into.append(_Chunk(acquisition, data, timestamp))
            elif self.position < total:
                raise RuntimeError(
                    f"get_data_since({self.position}) returned no samples, "
                    f"but {total} are recorded"
                )
            self.position = int(reply["start"]) + count
            if self.position >= total:
                # caught up; a reply cut at the chunk size is fetched on at once
                return


@dataclass(frozen=True)
class AcquisitionGoal:
    """When an acquisition channel ends a cycle: the value given to
    `SECoPAcquisitionDevice.prepare`.

    :param goal: written to the 'goal' parameter: the cycle ends when 'value'
        reaches it. None leaves 'goal' unchanged.
    :param enable: written to the 'goal_enable' parameter: whether the goal
        ends the cycle at all. None leaves 'goal_enable' unchanged. A module
        with a 'goal' but no 'goal_enable' always has its goal active.
    """

    goal: Any = None
    enable: bool | None = None


class SECoPAcquisitionChannelDevice(SECoPReadableDevice):
    """
    SECoP device for a module with the interface class "AcquisitionChannel":
    one measured quantity of a data acquisition, whose cycles its
    `SECoPAcquisitionControllerDevice` runs. A channel listed by a controller
    is a child device of that controller, named by its role.

    ``read()`` gives its 'value', and the result of 'get_data' if the module
    has that command. While its controller flies, the channel buffers every
    update of 'value' (unless it has 'get_data'), for the controller's
    ``collect_pages()``.

    A module with the command 'get_data_since' (exported as
    '_get_data_since', by the interface class '_BufferedAcquisitionChannel' of
    nodebook) serves its samples in chunks while the acquisition runs. Then
    each ``collect_pages()`` hands over the samples recorded since the one
    before, one event per sample, and ``read()`` gives all samples of the
    latest acquisition. Neither runs 'get_data'.

    `SECoPAcquisitionDevice` is a controller and a channel in one module.
    """

    hinted_signals: list[str] = ["value"]

    def __init__(
        self,
        sri: str = "",  # SECoP resource identifier host:port:optional[module]
        name: str = "",
        connector: SECoPDeviceConnector | None = None,
        loglevel=logging.INFO,
        logdir: str | None = None,
    ):
        # the result of 'get_data' was collected after its cycle ended
        self._data_collected = False

        # with 'get_data_since': the samples of the acquisition are read while
        # it runs, and those not yet collected
        self._chunk_reader: _ChunkReader | None = None
        self._reading = False
        self._pending: list[_Chunk] = []

        # signal name -> buffered updates
        self._buffers: dict[str, _ReadingBuffer] = {}
        self._subscriptions: list[tuple[SignalR, Callback]] = []

        super().__init__(
            sri=sri, name=name, connector=connector, loglevel=loglevel, logdir=logdir
        )

    @property
    def _secclient(self) -> AsyncSecopClient | None:
        """None in mock mode, where there is no SEC node to talk to."""
        return None if self._mock is not None else self._client

    @property
    def _get_data(self) -> Command | None:
        """The module's 'get_data' command, if it has one."""
        command = getattr(self, "get_data", None)
        return command if isinstance(command, Command) else None

    @property
    def _incremental(self) -> bool:
        """Whether the module serves its samples in chunks while the
        acquisition runs: it has the command 'get_data_since'. Not in mock
        mode, where there is no SEC node to fetch from."""
        return self._secclient is not None and isinstance(
            getattr(self, "get_data_since", None), Command
        )

    def _get_data_since_type(self) -> Any:
        """The SECoP datatype of 'get_data_since'."""
        assert self._secclient is not None
        commands = self._secclient.modules[self._module]["commands"]
        return commands["get_data_since"]["datatype"]

    @property
    def _chunks(self) -> _ChunkReader:
        """The reader of the samples, with 'get_data_since'."""
        if self._chunk_reader is None:
            self._chunk_reader = _ChunkReader(
                self._fetch_since,
                beyond=self._get_data_since_type().argument.max,
                logger=self._logger,
            )
        return self._chunk_reader

    async def _fetch_since(self, start: int) -> tuple[Mapping[str, Any], float]:
        assert self._secclient is not None
        result, qualifiers = await self._secclient.exec_command(
            self._module, "get_data_since", start
        )
        return result, qualifiers.get("t", ttime.time())

    async def _apply_goal(self, value: AcquisitionGoal) -> None:
        """Write 'goal' and 'goal_enable'."""
        if value.goal is not None:
            goal = getattr(self, "goal", None)
            if not isinstance(goal, SignalW):
                raise ValueError(f"{self.name} has no writable 'goal' parameter")
            await goal.set(value.goal)

        if value.enable is not None:
            goal_enable = getattr(self, "goal_enable", None)
            if isinstance(goal_enable, SignalW):
                await goal_enable.set(value.enable)
            elif not value.enable:
                raise ValueError(
                    f"{self.name} has no writable 'goal_enable' parameter: "
                    f"its goal is always active"
                )

    # --- one cycle, as seen by the channel ---------------------------------

    async def _before_go(self) -> None:
        """Before 'go' starts a cycle: with 'get_data_since', note which
        acquisition 'go' starts (or continues)."""
        if self._incremental:
            await self._chunks.expect_new()

    def _cycle_started(self, buffer: bool) -> None:
        """A cycle starts. With ``buffer``, buffer the updates of 'value' from
        now on (unless the module has 'get_data'), or with 'get_data_since',
        read the samples of the acquisition."""
        self._data_collected = False
        if not buffer:
            return
        if self._incremental:
            self._reading = True
        elif self._get_data is None:
            self._start_buffering()

    async def _acquisition_ended(self) -> bool | None:
        """With 'get_data_since': whether the acquisition of the cycle has
        ended, which a hold does not; None if 'go' has not started it."""
        return await self._chunks.has_ended()

    async def _cycle_ended(self) -> None:
        """The cycle has ended: stop buffering, fetch the final 'value', and
        the samples not read yet (also after an ERROR end)."""
        reading = self._reading
        buffering = bool(self._subscriptions)
        self._stop_buffering()
        if self._secclient is None:
            return
        if reading:
            await self._chunks.read_new(self._pending)
        # the update of the final value may only arrive after the status
        # update: ask for it, so read() and the buffer have the result
        await self._secclient.get_parameter(self._module, "value", trycache=False)
        if buffering:
            await self._buffer_final_value()

    async def _buffer_final_value(self) -> None:
        """Buffer the 'value' read at the end of the cycle, unless its update
        was buffered already: the SEC node may give an unchanged value a new
        timestamp on reading it, which would buffer it twice."""
        signals = self._collected_signals()
        buffers = [self._buffers[signal.name] for signal in signals]
        readings = [
            (await signal.read(cached=False))[signal.name] for signal in signals
        ]
        # a struct/tuple 'value' is one row: compare and append all members
        # together, so they stay aligned
        if all(
            len(buffer) and np.array_equal(buffer.last_value, reading["value"])
            for buffer, reading in zip(buffers, readings, strict=True)
        ):
            return
        for buffer, reading in zip(buffers, readings, strict=True):
            buffer.append(reading["value"], reading["timestamp"])

    # --- buffering -------------------------------------------------------

    def _collected_signals(self) -> list[SignalR]:
        """'value', or its members if it is a struct/tuple: buffered and
        collected together, one row per update."""
        if isinstance(value := getattr(self, "value", None), SignalR):
            return [value]
        return self._split_signals("value")

    def _start_buffering(self) -> None:
        self._stop_buffering()
        for signal in self._collected_signals():
            buffer = self._buffers.setdefault(signal.name, _ReadingBuffer())
            # the reading given at once on subscribing is from before the cycle
            subscribed = [False]

            def on_reading(
                reading: dict[str, Reading],
                buffer: _ReadingBuffer = buffer,
                subscribed: list[bool] = subscribed,
            ) -> None:
                if not subscribed[0]:
                    return
                for update in reading.values():
                    last = buffer.last_timestamp
                    # the reply to an explicit read can repeat an update
                    if last is None or update["timestamp"] > last:
                        buffer.append(update["value"], update["timestamp"])

            signal.subscribe_reading(on_reading)
            subscribed[0] = True
            self._subscriptions.append((signal, on_reading))

    def _stop_buffering(self) -> None:
        self._reading = False
        for signal, callback in self._subscriptions:
            signal.clear_sub(callback)
        self._subscriptions.clear()

    def _clear_buffers(self) -> None:
        for buffer in self._buffers.values():
            buffer.clear()
        self._pending.clear()

    # --- get_data --------------------------------------------------------

    def _get_data_key(self) -> str:
        return f"{self.name}-get_data"

    async def _get_data_reading(self, get_data: Command) -> Reading:
        """Run 'get_data': its result, timestamped by the SEC node."""
        if self._secclient is None:
            # mock mode: the mocked command
            return Reading(
                value=np.asarray(await get_data.execute()), timestamp=ttime.time()
            )
        backend = getattr(get_data._connector, "_init_backend", None)
        res_type: SECoPdtype | None = getattr(backend, "_res_type", None)
        result, qualifiers = await self._secclient.exec_command(
            self._module, "get_data"
        )
        if res_type is not None:
            res_type.update_dtype(result)
            result = res_type.secop2val(result)
        return Reading(
            value=np.asarray(result), timestamp=qualifiers.get("t", ttime.time())
        )

    async def _get_data_datakey(self, get_data: Command) -> DataKey:
        backend = getattr(get_data._connector, "_init_backend", None)
        res_type: SECoPdtype | None = getattr(backend, "_res_type", None)
        if self._secclient is None or res_type is None:
            # mock mode: the result datatype is not known
            return DataKey(dtype="array", shape=[None], source=self._get_data_key())
        # the shape of an array result is only known from a result
        result, _ = await self._secclient.exec_command(self._module, "get_data")
        res_type.update_dtype(result)
        source = (
            f"{self._secclient.uri}:{self._secclient.nodename}:{self._module}:get_data"
        )
        # the shape of this result, also where the datatype leaves it open
        return describedict_to_datakey(
            {**res_type.get_datakey(), "shape": res_type.shape, "source": source}
        )

    # --- get_data_since --------------------------------------------------

    async def _read_samples(self) -> Reading:
        """All samples of the latest acquisition so far, fetched in chunks
        with 'get_data_since' (one large 'get_data' reply could block the SEC
        node for long)."""
        reader = _ChunkReader(self._fetch_since, self._chunks.beyond, self._logger)
        chunks: list[_Chunk] = []
        await reader.read_new(chunks)
        # if another acquisition started meanwhile, only its samples
        chunks = [c for c in chunks if c.acquisition == reader.acquisition]
        if chunks:
            value = np.concatenate([c.data for c in chunks])
        else:
            matrix = self._get_data_since_type().result.members["data"]
            value = np.empty((0, *sample_shape(matrix)), np.dtype(matrix.elementtype))
        timestamp = chunks[-1].timestamp if chunks else ttime.time()
        return Reading(value=value, timestamp=timestamp)

    def _samples_datakey(self, shape: Sequence[int | None]) -> DataKey:
        """The data key of samples from 'get_data_since', of the given shape.
        Its numpy type and unit are those of the channel's samples."""
        assert self._secclient is not None
        matrix = self._get_data_since_type().result.members["data"]
        dtype = np.dtype(matrix.elementtype)
        datainfo = matrix
        if list(shape[:1]) == [None]:
            # all samples of an acquisition: the matrix of 'get_data', if the
            # module has it, rather than that of one chunk
            commands = self._secclient.modules[self._module]["commands"]
            get_data = commands.get("get_data", {}).get("datatype")
            if is_matrix(whole := getattr(get_data, "result", None)):
                datainfo = whole
        describe_dict: dict[str, Any] = {
            "dtype": (
                "array" if shape else "integer" if dtype.kind in "iu" else "number"
            ),
            "dtype_numpy": dtype.str,
            "shape": list(shape),
            "source": (
                f"{self._secclient.uri}:{self._secclient.nodename}:{self._module}"
                f":get_data_since"
            ),
            "SECOP_datainfo": str(datainfo.export_datatype()),
        }
        value = self._secclient.modules[self._module]["parameters"].get("value", {})
        value_info = value.get("datainfo", {})
        # the unit of an array 'value' is that of its members
        while value_info.get("type") == "array":
            value_info = value_info.get("members", {})
        if unit := value_info.get("unit"):
            describe_dict["units"] = unit
        return describedict_to_datakey(describe_dict)

    async def read(self) -> dict[str, Reading]:
        """The readings of the module, and the result of 'get_data' if the
        module has that command: with 'get_data_since', all samples of the
        latest acquisition, fetched in chunks."""
        reading = await super().read()
        if self._incremental:
            reading[self._get_data_key()] = await self._read_samples()
        elif (get_data := self._get_data) is not None:
            reading[self._get_data_key()] = await self._get_data_reading(get_data)
        return reading

    async def describe(self) -> dict[str, DataKey]:
        description = await super().describe()
        if self._incremental:
            # the number of samples differs from one acquisition to the next
            matrix = self._get_data_since_type().result.members["data"]
            description[self._get_data_key()] = self._samples_datakey(
                [None, *sample_shape(matrix)]
            )
        elif (get_data := self._get_data) is not None:
            description[self._get_data_key()] = await self._get_data_datakey(get_data)
        return description

    # --- collecting ------------------------------------------------------

    async def _describe_stream(self) -> dict[str, DataKey]:
        """The data keys of the channel's collected stream: one sample from
        'get_data_since', the result of 'get_data', or the updates of
        'value'."""
        if self._incremental:
            matrix = self._get_data_since_type().result.members["data"]
            return {self._get_data_key(): self._samples_datakey(sample_shape(matrix))}
        if (get_data := self._get_data) is not None:
            return {self._get_data_key(): await self._get_data_datakey(get_data)}
        data_keys: dict[str, DataKey] = {}
        for signal in self._collected_signals():
            data_keys.update(await signal.describe())
        return data_keys

    async def _collect_page(self, cycle_running: bool) -> PartialEventPage | None:
        """The data collected since the last call, or None if there is none."""
        if self._incremental:
            if self._reading:
                await self._chunks.read_new(self._pending)
            return self._take_samples()

        if (get_data := self._get_data) is not None:
            if self._data_collected:
                # the result of this cycle was already handed over
                return None
            # collected before its cycle ended: collect it again later
            self._data_collected = not cycle_running
            reading = await self._get_data_reading(get_data)
            key = self._get_data_key()
            return PartialEventPage(
                data={key: [reading["value"]]},
                timestamps={key: [reading["timestamp"]]},
                time=[reading["timestamp"]],
            )

        signals = self._collected_signals()
        buffers = [self._buffers.get(signal.name) for signal in signals]
        # the members of a struct/tuple 'value' all update together
        count = min((len(buffer) if buffer else 0) for buffer in buffers)
        if count == 0:
            return None
        data: dict[str, list[Any]] = {}
        timestamps: dict[str, list[Any]] = {}
        time: list[float] = []
        for signal, buffer in zip(signals, buffers, strict=True):
            assert buffer is not None
            data[signal.name], timestamps[signal.name] = buffer.take(count)
            time = time or timestamps[signal.name]
        return PartialEventPage(data=data, timestamps=timestamps, time=time)

    def _take_samples(self) -> PartialEventPage | None:
        """The samples read with 'get_data_since' and not collected yet: one
        event per sample, stamped with the time of the reply it came in."""
        if not self._pending:
            return None
        key = self._get_data_key()
        data: list[Any] = []
        timestamps: list[float] = []
        for chunk in self._pending:
            # scalars as Python numbers, arrays as one ndarray per sample
            samples = chunk.data.tolist() if chunk.data.ndim == 1 else list(chunk.data)
            data.extend(samples)
            timestamps.extend([chunk.timestamp] * len(samples))
        self._pending.clear()
        return PartialEventPage(
            data={key: data}, timestamps={key: timestamps}, time=list(timestamps)
        )
