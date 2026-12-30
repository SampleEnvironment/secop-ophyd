import warnings

import pytest
from ophyd_async.core import Device, init_devices, soft_signal_rw, walk_devices

from secop_ophyd.devices import SECoPNodeDevice
from secop_ophyd.devices.base import TILED_MAX_NAME_LENGTH, warn_on_long_device_names


class _ChildDevice(Device):
    def __init__(self, name: str = "") -> None:
        self.sig = soft_signal_rw(int)
        super().__init__(name=name)


def test_warns_when_device_name_too_long():
    device = _ChildDevice()
    device.set_name("x" * (TILED_MAX_NAME_LENGTH + 1))

    with pytest.warns(UserWarning, match="too long for tiled storage"):
        warn_on_long_device_names(walk_devices(device))


def test_no_warning_when_device_name_within_limit():
    device = _ChildDevice()
    device.set_name("short_name")

    with warnings.catch_warnings():
        warnings.simplefilter("error")
        warn_on_long_device_names(walk_devices(device))


def test_length_is_counted_in_bytes():
    device = _ChildDevice()
    # "-sig" is added for the child; "µ" has two bytes
    device.set_name("µ" * (TILED_MAX_NAME_LENGTH // 2))

    with pytest.warns(UserWarning, match="too long for tiled storage"):
        warn_on_long_device_names(walk_devices(device))


def test_warning_checks_the_final_name(RE, nested_struct_sim):  # noqa: N803
    """init_devices() names the node after its variable until it is connected
    and gets its equipment id: only the latter counts."""
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        with init_devices():
            a_variable_name_that_is_too_long_for_the_storage_of_tiled = SECoPNodeDevice(
                nested_struct_sim.uri
            )
    node = a_variable_name_that_is_too_long_for_the_storage_of_tiled

    warned = sorted(
        str(w.message).split("'")[1]
        for w in caught
        if "too long for tiled storage" in str(w.message)
    )
    too_long = sorted(
        dev.name
        for dev in walk_devices(node).values()
        if len(dev.name) > TILED_MAX_NAME_LENGTH
    )
    assert too_long
    assert warned == too_long
