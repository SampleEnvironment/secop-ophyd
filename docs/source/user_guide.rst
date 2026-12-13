User Guide
==========

This guide covers common usage patterns and best practices for SECoP-Ophyd.

.. contents:: Table of Contents
   :local:
   :depth: 2

Device Connection
-----------------

Basic Connection
~~~~~~~~~~~~~~~~

Connect to a SECoP node using its IP address and port:

.. code-block:: python

    from ophyd_async.core import init_devices
    from secop_ophyd.devices import SECoPNodeDevice

    with init_devices():
        device = SECoPNodeDevice('192.168.1.100:10767')

The device tree is automatically built from the node's descriptive data during the ``init_devices()`` context.

**Important:** The connection must be established within an ``init_devices()`` context manager, which handles the asynchronous connection setup.

Device Naming
~~~~~~~~~~~~~

By default, devices use the SECoP node's ``equipment_id`` property as their name. You can customize this:

.. code-block:: python

    # Default: uses equipment_id from SECoP node
    device = SECoPNodeDevice('192.168.1.100:10767')
    print(device.name)  # e.g., "CRYO-01"

    # Custom name
    device = SECoPNodeDevice('192.168.1.100:10767', name='my_cryostat')
    print(device.name)  # "my_cryostat"

    # With prefix (useful for multiple similar devices)
    device = SECoPNodeDevice(
        '192.168.1.100:10767',
        prefix='beamline_A_',
        name='cryo'
    )
    print(device.name)  # "beamline_A_cryo"

Connection Parameters
~~~~~~~~~~~~~~~~~~~~~

The :class:`~secop_ophyd.devices.node.SECoPNodeDevice` constructor accepts the following parameters:

.. code-block:: python

    SECoPNodeDevice(
        sec_node_uri: str,           # Required: 'host:port' format
        prefix: str = "",            # Optional: prefix for device name
        name: str = "",              # Optional: custom device name
        loglevel: str = "INFO",      # Optional: logging level
        logdir: str | None = None    # Optional: log file directory
    )

**Parameters explained:**

- ``sec_node_uri`` (required): Connection string in ``'host:port'`` format

  - ``'localhost:10767'`` - Local SECoP node
  - ``'192.168.1.100:10767'`` - Network device
  - ``'device.example.com:10767'`` - Domain name

- ``prefix`` (optional): String prefix added to the device name. Useful when managing multiple devices.

- ``name`` (optional): Custom name for the device. If not provided, the device uses the SECoP node's ``equipment_id`` property.

- ``loglevel`` (optional): Control logging verbosity. Options: ``"DEBUG"``, ``"INFO"``, ``"WARNING"``, ``"ERROR"``, ``"CRITICAL"``

- ``logdir`` (optional): Directory path for storing log files. If ``None``, the default logdir ``.secop-ophyd/`` is set.

**Examples:**

.. code-block:: python

    # Minimal connection
    device = SECoPNodeDevice('192.168.1.100:10767')

    # With custom name
    device = SECoPNodeDevice('192.168.1.100:10767', name='cryo_controller')

    # With prefix and logging to file
    device = SECoPNodeDevice(
        '192.168.1.100:10767',
        prefix='lab1_',
        loglevel='DEBUG',
        logdir='/var/log/secop'
    )

Logging Configuration
~~~~~~~~~~~~~~~~~~~~~

SECoP-Ophyd provides default logging for debugging and monitoring. Logs are written to rotating hourly log files (48 hours retention).

**Default Logging:**

.. code-block:: python

    # Logs written to .secop-ophyd/secop-ophyd.log (default)
    device = SECoPNodeDevice('localhost:10767')

    # Change log level
    device = SECoPNodeDevice('localhost:10767', loglevel="DEBUG")

**Custom Log Directory:**

.. code-block:: python

    # Write logs to custom directory
    device = SECoPNodeDevice(
        'localhost:10767',
        loglevel="DEBUG",
        logdir="/var/log/secop"
    )

    # Logs written to: /var/log/secop/secop-ophyd.log

**Log File Behavior:**

- Default location: ``.secop-ophyd/`` in current working directory
- Log files rotate hourly with 48-hour retention
- Multiple devices can share the same log file
- Logs use UTC timestamps for consistency

**Log Levels:**

- ``DEBUG``: Detailed protocol messages, useful for troubleshooting
- ``INFO``: General operational information (default)
- ``WARNING``: Warning messages only
- ``ERROR``: Error messages only
- ``CRITICAL``: Critical errors only

Device Structure
----------------

Understanding the Hierarchy
~~~~~~~~~~~~~~~~~~~~~~~~~~~

A SECoP-Ophyd device follows this structure:

.. code-block:: text

    SECoPNodeDevice (Node)
    ├── SECoPMoveableDevice (Module)
    │   ├── parameter_a (Signal)
    │   ├── parameter_b (Signal)
    │   └── command_x (Method)
    └── SECoPReadableDevice (Module)
        ├── parameter_c (Signal)
        └── command_y (Method)

Example with a temperature controller:

.. code-block:: text

    device
    ├── temperature_controller
    │   ├── value          # Current temperature (readable)
    │   ├── target         # Target temperature (readable/writable)
    │   ├── ramp           # Ramp rate (readable/writable)
    │   ├── status         # Device status
    │   └── reset()        # Reset command
    └── pressure_sensor
        └── value          # Current pressure (readable)

Working with Signals
--------------------

Reading Signals
~~~~~~~~~~~~~~~

Read single values:

.. code-block:: python

    from bluesky.plan_stubs import rd

    def read_temperature():
        value = yield from rd(device.temperature.value)
        print(f"Temperature: {value}")
        return value

    RE(read_temperature())


Setting Signals
~~~~~~~~~~~~~~~

There's an important distinction when setting values on settable devices (SECoP modules with the ``Writable`` or ``Drivable`` interface class):

**Module-level vs Signal-level Setting**

For a movable device like a temperature controller, you can set the target it should drive toward at two levels:

1. **Module-level** (preferred): ``device.temperature_controller.set(value)``

   - Sets the target parameter AND waits for the device to reach the setpoint
   - Returns a status that completes only when the module returns to IDLE state
   - Use this when you want to wait for the operation to complete

2. **Signal-level**: ``device.temperature_controller.target.set(value)``

   - Only sets the target parameter value
   - Returns immediately once the parameter is written
   - Use this for setting config parameters

**Examples:**

.. code-block:: python

    from bluesky.plan_stubs import mv, abs_set

    # Module-level set - waits until temperature is reached
    RE(abs_set(device.temperature_controller, 300))

    # Signal-level set - returns immediately after setting target
    RE(abs_set(device.temperature_controller.target, 300))

    # Explicitly control wait behavior
    RE(abs_set(device.temperature_controller, 300, wait=True))   # Wait for completion
    RE(abs_set(device.temperature_controller, 300, wait=False))  # Don't wait


.. note::

   For ``Writable`` and ``Drivable`` modules, prefer module-level ``set()`` to ensure operations complete before proceeding. A ``Writable`` (:class:`~secop_ophyd.devices.writable.SECoPWritableDevice`) is set the same way as a ``Drivable``, but has no ``stop()``. For other parameters, use signal-level ``set()``.

Arrays of Variable Length
~~~~~~~~~~~~~~~~~~~~~~~~~

A SECoP array whose ``minlen`` and ``maxlen`` differ can have another length
at every reading. For an array of numbers or booleans whose innermost
dimension is the variable one, the data key declares that dimension as
``None`` (for example ``[None]``, or ``[3, None]`` for three rows of variable
length), and the value is a numpy array (nested lists if the rows of one value
differ in length). ``TiledWriter`` stores such a key as a ragged array, which
needs ``bluesky-tiled-plugins[ragged]``.

Other arrays of variable length keep the shape of their latest value in the
data key, and their value is a nested list: arrays of strings or enums, and
nested arrays with a variable outer dimension. A ragged array can not hold
these.

Devices with a Struct or Tuple Target
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The ``target`` and ``value`` of a ``Writable`` or ``Drivable`` module may be a
SECoP struct or tuple. Such a ``Drivable`` is a
:class:`~secop_ophyd.devices.drivable.SECoPCompositeMoveableDevice`; the class is
chosen automatically when the node is connected and when device classes are
generated. A ``Writable`` is a
:class:`~secop_ophyd.devices.writable.SECoPWritableDevice` for every datatype.

Its position has two forms, because a Bluesky event can only hold scalars and
arrays:

- ``set()`` takes the whole target, as a ``dict`` for a struct and a ``tuple``
  for a tuple. ``locate()`` returns setpoint and readback in the same form.
- ``read()`` and ``describe()`` have one data key per member, from the
  read-only signals ``target_<member>`` and ``value_<member>`` (``target_0``,
  ``target_1``, ... for a tuple).

.. code-block:: python

    from bluesky.plan_stubs import locate, mv

    # move both axes, wait until the module is IDLE again
    RE(mv(device.stage, {"x": 1.0, "y": 2.5}))

    # needs RunEngine(call_returns_result=True), see the tutorial
    # {"stage": {"setpoint": {"x": 1.0, "y": 2.5}, "readback": {"x": 1.0, "y": 2.5}}}
    location = RE(locate(device.stage)).plan_result

    # the same readback, member by member
    await device.stage.value_x.get_value()  # 1.0

``set()`` is the only way to change a struct or tuple target: there is no
signal-level ``target.set()``, and the member signals are read-only. In a generated device
class the target is typed with a ``TypedDict`` (or a ``tuple[...]``), so a type
checker reports a missing member or a wrong member type.

.. note::

   Plans that calculate with positions, such as ``mvr``, ``scan`` or
   ``rel_scan``, cannot be used with a struct or tuple target.

Acquisitions
------------

A module with the interface class ``Acquisition`` (or the legacy
``Triggerable``) is a
:class:`~secop_ophyd.devices.acquisition.control.SECoPAcquisitionDevice`. One acquisition
cycle runs from the module's ``go`` command until its status leaves ``BUSY``.
It can be used in step scans and as a flyer.

In a step scan, ``trigger()`` runs one cycle and ``read()`` returns the
``value`` at its end. For a module with a ``get_data`` command, ``read()``
also returns the result of ``get_data``:

.. code-block:: python

    from bluesky.plans import count

    RE(count([device.detector], num=5))

As a flyer, ``prepare()`` takes an
:class:`~secop_ophyd.devices.acquisition.channel.AcquisitionGoal` (or ``None``). It writes
``goal`` and ``goal_enable`` and runs the module's own ``prepare`` command, if
the module has one. ``kickoff()`` sends ``go`` and ``complete()`` waits until
the cycle has ended. ``prepare()`` must come before every ``kickoff()``.

.. code-block:: python

    import bluesky.plan_stubs as bps
    from secop_ophyd.devices import AcquisitionGoal

    def fly(det):
        yield from bps.open_run()
        yield from bps.stage(det)
        # end the cycle when 'value' reaches 1000
        yield from bps.prepare(det, AcquisitionGoal(goal=1000, enable=True), wait=True)
        yield from bps.kickoff(det, wait=True)
        yield from bps.complete(det, wait=True)
        yield from bps.collect(det)
        yield from bps.unstage(det)
        yield from bps.close_run()

    RE(fly(device.detector))

``collect()`` writes the data of the cycle into a stream named after the device:

- If the module has a ``get_data_since`` command (see
  :ref:`chunked-acquisition-data`), the stream holds every sample of the
  acquisition, one event per sample.
- If the module has a ``get_data`` command, the stream holds its result.
  ``get_data`` may return an ordinary SECoP array or the ``matrix``
  datatype the specification asks for.
- Otherwise the device buffers every update of ``value`` the SEC node sends
  between ``kickoff()`` and ``complete()``, and the stream holds them all. How
  many updates there are depends on the node: some send intermediate values
  while acquiring, others only the final one.

``collect()`` can also run while the cycle is still running. Each call hands
over the data gathered since the previous one. To record data while the
acquisition runs, let bluesky collect periodically until ``complete()``
returns:

.. code-block:: python

    def fly_live(det):
        yield from bps.open_run()
        yield from bps.stage(det)
        yield from bps.prepare(det, None, wait=True)
        yield from bps.kickoff(det, wait=True)
        # collect every 2 s until the acquisition has ended
        yield from bps.collect_while_completing([det], [det], flush_period=2)
        yield from bps.unstage(det)
        yield from bps.close_run()

``stop()`` ends a running cycle with the module's ``stop`` command. When the
RunEngine pauses, the device stops a cycle that it started itself. On resume,
the RunEngine runs the plan again from its last checkpoint, which starts a new
cycle.

Controllers and Channels
~~~~~~~~~~~~~~~~~~~~~~~~

An acquisition can also be split over several modules: an
``AcquisitionController`` runs the cycles, and ``AcquisitionChannel`` modules
each hold one measured quantity. The controller lists its channels by role in
its ``acquisition_channels`` property, for example
``{"t": "timer", "monitor": "monitor"}``.

The controller is a
:class:`~secop_ophyd.devices.acquisition.control.SECoPAcquisitionControllerDevice`. It is used
like a single-module acquisition. Its channels are
:class:`~secop_ophyd.devices.acquisition.channel.SECoPAcquisitionChannelDevice` child devices
of the controller, named by their role, and are not module devices of the node:

.. code-block:: python

    control = device.control
    control.t                 # the channel module 'timer'
    control.channels          # {"t": control.t, "monitor": control.monitor}

    # a step scan records the 'value' of every channel
    RE(count([control], num=5))

    # prepare() takes the goals by role
    RE(fly(control, {"t": AcquisitionGoal(goal=10, enable=True)}))

``collect()`` writes one stream per channel, named after the channel
(``<node>-control-t``, ``<node>-control-monitor``). Each stream holds the
``get_data`` result or the buffered updates of that channel, as described
above. A role that is not a valid Python name, or that is already used on the
controller, gets cleaned up: the role ``read`` becomes ``control.read_``. A
warning names the attribute. A channel that no controller lists stays a module
device of the node.

.. _chunked-acquisition-data:

Fetching Data While the Acquisition Runs
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Some channels keep every sample of an acquisition and serve it in chunks with
a ``get_data_since`` command (exported as ``_get_data_since``, for example by
the interface class ``_BufferedAcquisitionChannel`` of nodebook's SEC nodes).
``get_data_since(start)`` returns the samples from index ``start`` on, at most
a node-defined number of them, together with the id of the acquisition, the
number of samples recorded so far and whether the acquisition has ended. The
samples come as a SECoP ``matrix``, whose sample dimension is the last one.

For such a channel:

- ``collect()`` hands over only the samples recorded since the previous call,
  one event per sample, also while the acquisition runs. The pages of all
  calls add up to the whole acquisition, without overlap. Each event is
  stamped with the time of the reply it came in; for the time of each sample,
  use the channel that records it (often the role ``t``), whose samples line
  up by index with those of the other channels.
- ``describe_collect()`` describes one sample, from the node description: it
  fetches no data.
- ``complete()`` waits until the acquisition has ended, not just until the
  module has left ``BUSY``: a held acquisition goes on with the next ``go``.
  If the acquisition ends in ``ERROR`` (for example with a full buffer),
  ``complete()`` fetches the last samples before it raises, so a later
  ``collect()`` still hands them over.
- In a step scan, ``read()`` returns all samples of the latest acquisition,
  fetched in chunks. Neither this nor ``describe()`` runs ``get_data``, whose
  single reply can block the SEC node for long after a large acquisition.
  The number of samples differs from one acquisition to the next, so the
  first dimension of the data key's shape is ``None``. ``TiledWriter`` stores
  such a key as a ragged array, which needs ``bluesky-tiled-plugins[ragged]``.

secop-ophyd remembers which acquisition it reads and how far, so any number of
clients can fetch from the same channel. A new acquisition (one ``go`` that
does not continue a held one) starts over at its first sample.

.. note::

   A SECoP command whose name is also a bluesky method gets a trailing
   underscore: the ``prepare`` command of an acquisition is
   ``device.detector.prepare_``, since ``device.detector.prepare()`` is the
   bluesky ``prepare``.

Using SECoP Commands
--------------------

Command Basics
~~~~~~~~~~~~~~

SECoP commands are wrapped as bluesky plans. Use ``RE()`` to execute them. Commands should return immediately.
For some long-running operations, the device will go into a BUSY state, and you may want to wait until the device returns to IDLE state.

.. code-block:: python

    # Call a command without arguments
    RE(device.module.reset())

    # Call a command with arguments
    RE(device.module.configure(arg =  {'mode': 'auto', 'setpoint': 100}))

All commands plans accept a ``wait_for_idle`` parameter:

.. code-block:: python

    # Return immediately (default)
    RE(device.module.command(arg=value, wait_for_idle=False))

    # Wait for device to return to IDLE state
    RE(device.module.command(arg=value, wait_for_idle=True))

.. note::

   For commands that trigger long operations, set ``wait_for_idle=True`` to ensure the plan waits until the operation completes.


Return Values
~~~~~~~~~~~~~

Capture command return values:

.. code-block:: python

    def get_status():
        result = yield from device.module.get_info()
        print(f"Device info: {result}")
        return result

    info = RE(get_status())



.. _class-file-generation:

Class File Generation
---------------------

Why Generate Class Files?
~~~~~~~~~~~~~~~~~~~~~~~~~~

While SECoP-Ophyd works without them, class files provide:

- **IDE autocompletion** - See available modules and parameters
- **Type hints** - Catch errors before runtime
- **Documentation** - Understand device structure

Generating Class Files
~~~~~~~~~~~~~~~~~~~~~~~

``class_from_instance()`` is a coroutine. From synchronous code, run it on the
bluesky event loop (inside async code, ``await`` it instead):

.. code-block:: python

    from bluesky.run_engine import call_in_bluesky_event_loop

    # Connect to device
    with init_devices():
        device = SECoPNodeDevice('localhost:10800')

    # Generate class file in current directory
    call_in_bluesky_event_loop(device.class_from_instance())

    # Or specify output directory
    call_in_bluesky_event_loop(device.class_from_instance('/path/to/output'))


The generated code will look similar to the example below, with signals annotated with
their types and commands as method stubs. Enums are generated for parameters with the
SECoP enum type.

Enum classes are namespaced under the module device class and
parameter name. Should multipe enums have the same name, theyre members are merged,
and the class will be derived from ``SupersetEnum`` instead of ``StrictEnum``.

.. code-block:: python

    from typing import Annotated as A

    from ophyd_async.core import SignalR, SignalRW, StandardReadableFormat as Format, StrictEnum

    from numpy import ndarray

    from secop_ophyd.devices import ParameterType as ParamT, PropertyType as PropT, SECoPMoveableDevice, SECoPNodeDevice


    class Cryostat_Mode_Enum(StrictEnum):
        """mode enum for `Cryostat`."""

        RAMP = "ramp"
        PID = "pid"
        OPENLOOP = "openloop"


    class Cryostat(SECoPMoveableDevice):
        """A simulated cc cryostat with heat-load, specific heat for the sample and a temperature dependent heat-link between sample and regulation."""

        # Module Properties
        group: A[SignalR[str], PropT()]
        description: A[SignalR[str], PropT()]
        implementation: A[SignalR[str], PropT()]
        interface_classes: A[SignalR[ndarray], PropT()]
        features: A[SignalR[ndarray], PropT()]

        # Module Parameters
        value: A[SignalR[float], ParamT(), Format.HINTED_SIGNAL]  # regulation temperature; Unit: (K)
        status: A[SignalR[ndarray], ParamT()]  # current status of the module
        target: A[SignalRW[float], ParamT(), Format.HINTED_SIGNAL]  # target temperature; Unit: (K)
        ramp: A[SignalRW[float], ParamT()]  # ramping speed of the setpoint; Unit: (K/min)
        setpoint: A[SignalR[float], ParamT()]  # current setpoint during ramping else target; Unit: (K)
        mode: A[SignalRW[Cryostat_Mode_Enum], ParamT()]  # mode of regulation
        maxpower: A[SignalRW[float], ParamT()]  # Maximum heater power; Unit: (W)
        heater: A[SignalR[float], ParamT()]  # current heater setting; Unit: (%)
        heaterpower: A[SignalR[float], ParamT()]  # current heater power; Unit: (W)
        pid: A[SignalRW[ndarray], ParamT()]  # regulation coefficients
        p: A[SignalRW[float], ParamT()]  # regulation coefficient 'p'; Unit: (%/K)
        i: A[SignalRW[float], ParamT()]  # regulation coefficient 'i'
        d: A[SignalRW[float], ParamT()]  # regulation coefficient 'd'
        tolerance: A[SignalRW[float], ParamT()]  # temperature range for stability checking; Unit: (K)
        window: A[SignalRW[float], ParamT()]  # time window for stability checking; Unit: (s)
        timeout: A[SignalRW[float], ParamT()]  # max waiting time for stabilisation check; Unit: (s)


    class Cryo_7_frappy_demo(SECoPNodeDevice):
        """short description

        This is a very long description providing all the gory details about the stuff we are describing."""

        # Module Devices
        cryo: Cryostat

        # Node Properties
        equipment_id: A[SignalR[str], PropT()]
        firmware: A[SignalR[str], PropT()]
        description: A[SignalR[str], PropT()]
        _interfaces: A[SignalR[ndarray], PropT()]


.. note::

    Annotations for signals include:

    - **Signal type** (e.g., ``SignalR``, ``SignalRW``)
    - **Signal data type** (e.g., ``float``, ``str``,... (`SignalDatatype <https://blueskyproject.io/ophyd-async/main/_api/ophyd_async/ophyd_async.core.html#ophyd_async.core.SignalDatatypeT>`_)
    - **Format** declares if the signal represents a **read** or a **config** signal (`StandardReadableFormat <https://blueskyproject.io/ophyd-async/main/_api/ophyd_async/ophyd_async.core.html#ophyd_async.core.StandardReadableFormat>`_)
    - **SECoP attribute type** ``ParamT`` the signal represents a SECoP parameter (data is dynamic at runtime) or ``PropT`` the signal represents a SECoP property (static metadata at runtime, can only change on reconnect)




Using Generated Classes
~~~~~~~~~~~~~~~~~~~~~~~

.. code-block:: python

    # Import generated classes -- each node is written to its own file,
    # named after the node class, inside secop_ophyd_devs/, which is an
    # importable package
    from secop_ophyd_devs import MyDevice

    # Instatiate device using generated class
    with init_devices():
        cryo_node = MyDevice('localhost:10800')

    # Now you have autocompletion!
    cryo_node.cryo.  # IDE shows: value, target, ramp, status, etc.






.. warning::

   Regenerate class files whenever the static metadata of a SECoP node changes!
   This can happen on every new connection to a SEC node.




Best Practices
--------------

Connection Management
~~~~~~~~~~~~~~~~~~~~~

With or without a runengine involved always use ``init_devices()`` context manager:

.. code-block:: python

    # Good
    with init_devices():
        device = SECoPNodeDevice('localhost:10800')
    # Device is properly connected and cleaned up

    # Bad - no cleanup
    device = SECoPNodeDevice('localhost:10800')


Wait Strategies
~~~~~~~~~~~~~~~

Choose appropriate wait strategies for commands:

.. code-block:: python

    # Quick commands - no wait needed
    RE(device.module.get_status(wait_for_idle=False))

    # Long operations - wait for completion
    RE(device.motor.move_to(100, wait_for_idle=True))



Advanced Topics
---------------

Mixed Device Ecosystems
~~~~~~~~~~~~~~~~~~~~~~~

Use SECoP devices alongside EPICS, Tango, or other protocols:

.. code-block:: python

    from ophyd import EpicsMotor
    from ophyd_async.tango import TangoDevice

    # Mix different device types
    with init_devices():
        secop_temp = SECoPNodeDevice('localhost:10800')
        epics_motor = EpicsMotor('XF:31IDA-OP{Tbl-Ax:X1}Mtr', name='motor')
        tango_detector = TangoDevice('sys/tg_test/1')

    # Use together in plans
    RE(scan([tango_detector], epics_motor, 0, 10, 11))
    RE(mv(secop_temp.target, 300))


Further Resources
-----------------

- `SECoP Specification <https://sampleenvironment.github.io/secop-site/>`_
- `Ophyd-async Documentation <https://blueskyproject.io/ophyd-async/>`_
- `Bluesky Documentation <https://blueskyproject.io/bluesky/>`_
- `Frappy (SECoP Framework) <https://github.com/SampleEnvironment/frappy>`_
