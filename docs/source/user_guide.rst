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

Connect to a SEC node using its IP address and port:

.. code-block:: python

    from bluesky import RunEngine
    from ophyd_async.core import init_devices
    from secop_ophyd.devices import SECoPNodeDevice

    # init_devices() needs the event loop of the RunEngine. With
    # call_returns_result, RE(plan) returns a result object, whose plan_result
    # is the return value of the plan
    RE = RunEngine({}, call_returns_result=True)

    with init_devices():
        device = SECoPNodeDevice('192.168.1.100:10767')

The other examples in this guide use this ``RE`` and ``device``.

The device tree is automatically built from the node's descriptive data during the ``init_devices()`` context.

``init_devices()`` connects all devices that are created inside it, when its block ends. Before that, a ``SECoPNodeDevice`` has no modules yet. A generated class (see
:ref:`class-file-generation`) has them, but they cannot be used before they are connected.

Device Naming
~~~~~~~~~~~~~

By default, a device gets the SEC node's ``equipment_id`` as its name when it connects, with dots replaced by dashes. You can give it another name:

.. code-block:: python

    with init_devices():
        # Default: the equipment_id of the SEC node
        cryo = SECoPNodeDevice('192.168.1.100:10767')

        # Custom name
        magnet = SECoPNodeDevice('192.168.1.101:10767', name='my_magnet')

    print(cryo.name)    # e.g. "CRYO-01"
    print(magnet.name)  # "my_magnet"

The names of modules and signals start with the name of the node, for example
``my_magnet-field-ramp``. They are the data keys in the Bluesky documents. Tiled
limits their length, so keep the name of the node short, see :ref:`name-length`.

SECoPNodeDevice Arguments
~~~~~~~~~~~~~~~~~~~~~~~~~

The :class:`~secop_ophyd.devices.node.SECoPNodeDevice` constructor accepts the following arguments:

- ``sec_node_uri`` (required): Connection string in ``'host:port'`` format

  - ``'localhost:10767'`` - Local SEC node
  - ``'192.168.1.100:10767'`` - Network device
  - ``'device.example.com:10767'`` - Domain name

- ``name`` (optional): Custom name for the device. If not provided, the device uses the SEC node's ``equipment_id`` property.

- ``loglevel`` (optional): Control logging verbosity. Options: ``"DEBUG"``, ``"INFO"``, ``"WARNING"``, ``"ERROR"``, ``"CRITICAL"``

- ``logdir`` (optional): Directory path for storing log files. If ``None``, the default logdir ``.secop-ophyd/`` is set.

**Examples:**

.. code-block:: python

    # Minimal connection
    device = SECoPNodeDevice('192.168.1.100:10767')

    # With custom name
    device = SECoPNodeDevice('192.168.1.100:10767', name='cryo_controller')

    # With the log file in another directory
    device = SECoPNodeDevice('192.168.1.100:10767', logdir='/var/log/secop')

As in the first example, create the device inside ``init_devices()``.

Logging Configuration
~~~~~~~~~~~~~~~~~~~~~

SECoP-Ophyd provides default logging for debugging and monitoring. Logs are written to rotating hourly log files (48 hours retention).

**Log File Behavior:**

- The log file is ``secop-ophyd.log`` in ``logdir``. The default directory is ``.secop-ophyd/`` in the current working directory
- Log files rotate hourly (in UTC), and the last 48 are kept. The log entries have local timestamps
- Nodes with the same ``logdir`` share the log file
- All devices with the same host and port share one logger. Its log file is set by the first of them, a later ``logdir`` has no effect

**Log Levels:**

- ``DEBUG``: Currently the same messages as ``INFO``
- ``INFO``: General operational information (default)
- ``WARNING``: Only warnings and errors
- ``ERROR``: Only errors
- ``CRITICAL``: Only critical errors

.. note::

   At present, the log level of a node goes back to ``INFO`` when its modules are
   created. To log less, set it again after the node is connected, for example with
   ``logging.getLogger("frappy:localhost:10767").setLevel("WARNING")``.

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
    │   └── command_x (Command)
    └── SECoPReadableDevice (Module)
        ├── parameter_c (Signal)
        └── command_y (Command)

Example with a temperature controller:

.. code-block:: text

    device
    ├── temperature_controller
    │   ├── value          # Current temperature (readable)
    │   ├── target         # Target temperature (readable/writable)
    │   ├── ramp           # Ramp rate (readable/writable)
    │   ├── status_0       # Status code, e.g. IDLE or BUSY
    │   ├── status_1       # Status text
    │   └── reset          # Reset command
    └── pressure_sensor
        └── value          # Current pressure (readable)

The class of a module device follows from the interface class of the module:

==============================  ==========================================================================
Interface class                 Device class
==============================  ==========================================================================
``Readable``                    :class:`~secop_ophyd.devices.readable.SECoPReadableDevice`
``Writable``                    :class:`~secop_ophyd.devices.writable.SECoPWritableDevice`
``Drivable``                    :class:`~secop_ophyd.devices.drivable.SECoPMoveableDevice`, or
                                :class:`~secop_ophyd.devices.drivable.SECoPCompositeMoveableDevice`
                                (see :ref:`composite-target`)
``Acquisition``                 :class:`~secop_ophyd.devices.acquisition.control.SECoPAcquisitionDevice`
``AcquisitionController``       :class:`~secop_ophyd.devices.acquisition.control.SECoPAcquisitionControllerDevice`
``AcquisitionChannel``          :class:`~secop_ophyd.devices.acquisition.channel.SECoPAcquisitionChannelDevice`
``Communicator``                :class:`~secop_ophyd.devices.base.SECoPCommunicatorDevice`
==============================  ==========================================================================

The names of custom parameters and commands start with an underscore in SECoP.
SECoP-Ophyd removes it: the parameter ``_heater_mode`` becomes ``heater_mode``. If the rest of the name is one
that SECoP itself defines, the underscore stays: ``_mode`` is still ``_mode``.

.. _restrictions:

Restrictions on Datatypes and Names
-----------------------------------

SECoP allows more than Bluesky and Tiled can record. A SEC node can follow the
SECoP specification and still have parameters that SECoP-Ophyd leaves out, or
names that Tiled does not store. Check these two points before you use a new SEC
node, and keep them in mind when you develop one:

- **Datatypes:** use scalar parameters where possible. Structs and tuples are
  split into their members, and must not be nested.
- **Names:** keep the names of nodes, modules and parameters short. Together they
  must not be longer than 60 characters.

.. _struct-tuple-parameters:

Struct and Tuple Parameters
~~~~~~~~~~~~~~~~~~~~~~~~~~~

A Bluesky event can only hold scalars and arrays. SECoP-Ophyd therefore splits a
parameter that is a SECoP struct or tuple into several signals:

- **Reading:** each member gets its own read-only signal, named
  ``<parameter>_<member>`` for a struct, and ``<parameter>_0``,
  ``<parameter>_1``, ... for a tuple. The ``status`` of a module is a tuple, so it
  becomes ``status_0`` (the status code) and ``status_1`` (the status text).
- **Writing:** members cannot be written one by one. If the parameter is
  writable, an additional write-only signal, named like the parameter itself,
  writes the whole struct or tuple. It takes a ``dict`` for a struct and a
  ``tuple`` for a tuple. The ``target`` of a ``Writable`` or ``Drivable`` module is
  set through the module instead, see :ref:`composite-target`.

This only works for one level. The members must be scalars or arrays of scalars:

=======================================  ==============================
Datatype of the parameter                Result
=======================================  ==============================
Scalar, or array of scalars              One signal
Struct or tuple of scalars and arrays    One signal per member
Struct or tuple in a struct or tuple     No signal
Array of structs or tuples               No signal
=======================================  ==============================

.. warning::

   A parameter without a signal can be neither read nor set in a plan, and is not
   recorded. A Python warning names it when the device connects. If it is a
   parameter that the module's interface class needs, such as ``value`` or
   ``target``, the device cannot connect at all.

If you develop a SEC node, prefer several scalar parameters over a struct or tuple.
Each of them can then be read, set and recorded on its own, and works with all
Bluesky plans: ``scan`` and ``mvr``, for example, cannot move a module with a struct
or tuple as its target. Use a struct or tuple only for values that must be set
together, and keep it flat.

.. _name-length:

Length of Names
~~~~~~~~~~~~~~~

The name of a signal joins all names on the way to it in the device tree:

.. code-block:: text

    <node>-<module>-<parameter>
    <node>-<module>-<parameter>_<member>    (struct or tuple)

This name is the data key in the Bluesky documents. Tiled stores the data keys of
events as SQL columns, whose names can have at most 63 bytes. For each data key it
also stores a column for the timestamps, with ``ts_`` in front. This leaves **60
characters** for the name of a signal, fewer with non-ASCII characters.

That is used up quickly, most of all by struct members. This name has 73
characters:

.. code-block:: text

    sample_environment_reactor-gas_operation_mode-target_gas_source_selection

If a signal with a longer name is recorded in events while a ``TiledWriter`` is
subscribed, the plan fails with an error such as ``Invalid SQL identifier ... max bytes is
63``. Signals that are recorded as configuration are not affected.

The ``equipment_id`` of the SEC node, which is the default name of the device, is
often the longest part. You can replace it without changing the SEC node:

.. code-block:: python

    with init_devices():
        reactor = SECoPNodeDevice('192.168.1.100:10767', name='reactor')

The name above becomes ``reactor-gas_operation_mode-target_gas_source_selection``,
with 54 characters.

.. note::

   When a device connects, a Python warning lists the names that are too long for
   Tiled. At present it only appears above 63 characters, so names of 61 to
   63 characters fail without a warning. It also lists signals that are not recorded in
   events, for which the length does not matter.

Working with Signals
--------------------

The signals of struct and tuple parameters are described in
:ref:`struct-tuple-parameters`.

Reading Signals
~~~~~~~~~~~~~~~

Read the latest value of a signal in a plan with ``rd``. This neither triggers a
measurement nor records an event:

.. code-block:: python

    from bluesky.plan_stubs import rd

    def read_temperature():
        value = yield from rd(device.temperature_controller.value)
        print(f"Temperature: {value}")
        return value

    RE(read_temperature())

To record data, use modules or signals as detectors, for example in ``count``:

.. code-block:: python

    from bluesky.plans import count

    RE(count([device.temperature_controller, device.pressure_sensor], num=5))

    # Single signals, to record other parameters in every event
    RE(count([device.temperature_controller.value, device.temperature_controller.ramp], num=5))

Triggering a ``Readable`` module, as ``count`` does, asks the SEC node for a fresh
``value``. The events of a module have its ``value`` and, if it is settable, its
``target``. The data key of the ``value`` is ``<node>-<module>-value``, or just
``<node>-<module>`` for a ``Drivable`` whose ``target`` and ``value``
are scalars or arrays. The other
parameters are recorded once, as configuration, unless the SEC node or a generated
class marks them for reading. Bluesky ignores a signal that is listed together with
its own module, so list the ``value`` signal instead of the module in that case.

Setting Signals
~~~~~~~~~~~~~~~

There's an important distinction when setting values on settable devices (SECoP modules with the ``Writable`` or ``Drivable`` interface class):

**Module-level vs Signal-level Setting**

For a movable device like a temperature controller, you can set the target it should drive toward at two levels:

1. **Module-level** (preferred): ``device.temperature_controller.set(value)``

   - Sets the target parameter
   - Returns a status that completes only when the module has left its BUSY state. It fails if the module is in an ERROR or DISABLED state then
   - Use this when you want to wait for the operation to complete

2. **Signal-level**: ``device.temperature_controller.target.set(value)``

   - Only sets the target parameter value
   - Returns a status that completes once the parameter is written
   - Use this for setting config parameters, such as ``ramp``

**Examples:**

.. code-block:: python

    from bluesky.plan_stubs import abs_set, mv, one_shot, sleep, wait
    from bluesky.preprocessors import run_decorator

    # Module-level: mv waits until the module is no longer BUSY
    RE(mv(device.temperature_controller, 300))

    # Signal-level: mv waits until the parameter is written
    RE(mv(device.temperature_controller.ramp, 5))

    # one_shot records an event, which needs an open run
    @run_decorator()
    def ramp_and_measure():
        # abs_set does not wait, unless it is called with wait=True
        status = yield from abs_set(device.temperature_controller, 300, group="ramp")
        while not status.done:
            yield from one_shot([device.temperature_controller])
            yield from sleep(1)
        # raises an error if the move has failed
        yield from wait("ramp")

    RE(ramp_and_measure())

.. note::

   The SEC node decides when a move has ended: the value is not compared with
   the target, and a module in a warning state counts as done. If your
   experiment needs a certain accuracy, check the value in your plan.

   A ``Drivable`` that has a ``go`` command only starts to move with this
   command, not when its target is set. SECoP-Ophyd does not send ``go`` for it.

.. note::

   The RunEngine calls ``stop()`` on every device a plan has moved, at the end
   of each ``RE()`` call and when a plan is paused. For a ``Drivable`` this
   sends the module's ``stop`` command. So a move that a plan did not wait for
   ends with the plan, and a module that reacts to ``stop`` even when it is not
   moving (e.g. by going to a safe state) does so after every plan that has
   moved it.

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
nested arrays with a variable outer dimension. A ragged array cannot hold
these.

.. _composite-target:

Devices with a Struct or Tuple Target
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The ``target`` and ``value`` of a ``Writable`` or ``Drivable`` module may be a
SECoP struct or tuple. A ``Drivable`` where this is so for at least one of them is a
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

    from bluesky.plan_stubs import locate, mv, rd

    # move both axes, wait until the module is IDLE again
    RE(mv(device.xy_stage, {"x": 1.0, "y": 2.5}))

    locations = RE(locate(device.xy_stage)).plan_result
    # {"setpoint": {"x": 1.0, "y": 2.5}, "readback": {"x": 1.0, "y": 2.5}}
    location = locations[device.xy_stage.name]

    # one member of the readback
    x = RE(rd(device.xy_stage.value_x)).plan_result  # 1.0

If only one of ``target`` and ``value`` is a struct or tuple, the other one keeps its
scalar or array form.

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
the module has one. The goal parameters are optional in SECoP; with ``None``,
they are left as they are. ``kickoff()`` sends ``go`` and ``complete()`` waits until
the cycle has ended. ``prepare()`` must come before every ``kickoff()``.

.. code-block:: python

    import bluesky.plan_stubs as bps
    from secop_ophyd.devices import AcquisitionGoal

    def fly(det, goal=None):
        yield from bps.open_run()
        yield from bps.stage(det, wait=True)
        yield from bps.prepare(det, goal, wait=True)
        yield from bps.kickoff(det, wait=True)
        yield from bps.complete(det, wait=True)
        yield from bps.collect(det)
        yield from bps.unstage(det, wait=True)
        yield from bps.close_run()

    # end the cycle when 'value' reaches 1000
    RE(fly(device.detector, AcquisitionGoal(goal=1000, enable=True)))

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
over the data gathered since the previous one, except for a module that only has
``get_data``: there, each call returns the complete data measured so far. To record data while the
acquisition runs, let bluesky collect periodically until ``complete()``
returns:

.. code-block:: python

    def fly_live(det):
        yield from bps.open_run()
        yield from bps.stage(det, wait=True)
        yield from bps.prepare(det, None, wait=True)
        yield from bps.kickoff(det, wait=True)
        # collect every 2 s until the acquisition has ended
        yield from bps.collect_while_completing([det], [det], flush_period=2)
        yield from bps.unstage(det, wait=True)
        yield from bps.close_run()

``stop()`` ends a running cycle with the module's ``stop`` command. If the module
has none, ``stop()`` only logs a warning, and the cycle goes on until the SEC node
ends it. When the
RunEngine pauses, the device stops a cycle that it started itself in the same way.
On resume, the RunEngine runs the plan again from its last checkpoint. This starts a
new cycle, unless the old one could not be stopped and is still running.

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
samples, the ``get_data`` result or the buffered updates of that channel, as
described above. A role that is not a valid Python name, or that is already used on the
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
samples come as a SECoP ``matrix``, whose sample dimension is the last one in
the node's description, and the first one of the numpy array.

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

Using SECoP Commands
--------------------

Command Basics
~~~~~~~~~~~~~~

Every SECoP command is an ophyd-async ``Command`` device. In a plan, it is called
with the ``execute`` plan stub. A command that has neither an argument nor a
result is a ``TriggerableCommand``, which can also be used with ``trigger``:

.. code-block:: python

    from bluesky.plan_stubs import execute, trigger

    # A command without argument and result
    RE(trigger(device.module.reset, wait=True))

    # A struct argument is passed as one keyword argument per member
    RE(execute(device.module.configure, group="cmd", wait=True, mode="auto", setpoint=100))

    # Any other argument is called 'arg'
    RE(execute(device.module.load_program, group="cmd", wait=True, arg="ramp_1"))

A generated device class shows how each command is called (see
:ref:`class-file-generation`). In async code, ``await`` the command instead:
``await device.module.configure.execute(mode="auto", setpoint=100)``.

The module's ``stop`` command is not a ``Command`` device: it is the ``stop()``
method of the module device. Another command whose name is also a Bluesky method
gets a trailing underscore: the ``prepare`` command of an acquisition is
``device.detector.prepare_``, since ``device.detector.prepare()`` is the Bluesky
``prepare``.

Return Values
~~~~~~~~~~~~~

``execute`` returns a status. When the command is done, ``result()`` of the status
is the return value of the command:

.. code-block:: python

    def get_info():
        status = yield from execute(device.module.get_info, group="cmd", wait=True)
        return status.result()

    info = RE(get_info()).plan_result

Waiting for Long Operations
~~~~~~~~~~~~~~~~~~~~~~~~~~~

A SECoP command returns immediately. If the operation it has started takes
longer, the module goes into its BUSY state until the operation has finished.
The commands of a module with a status accept the argument ``wait_for_idle=True``
to wait for that:

.. code-block:: python

    RE(execute(device.module.home, group="cmd", wait=True, wait_for_idle=True))

The command as a whole, including this wait, times out after 10 seconds. For
operations that may take longer, wait for the module separately:

.. code-block:: python

    import asyncio
    from bluesky.plan_stubs import wait_for

    def home():
        yield from execute(device.module.home, group="cmd", wait=True)
        (task,) = yield from wait_for(
            [lambda: asyncio.wait_for(device.module.wait_for_idle(), timeout=120)]
        )
        # raises an error if the wait has failed or timed out
        task.result()

    RE(home())

``wait_for_idle()`` returns when the module is IDLE or in a warning state. It
does not raise an error if the operation fails: while the module is in an ERROR
or DISABLED state, it keeps waiting, so always give a timeout. For the
interface classes ``Acquisition`` and ``AcquisitionController`` it returns in that
case, so check the status afterwards.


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

    # Generate the class file in ./secop_ophyd_devs/
    call_in_bluesky_event_loop(device.class_from_instance())

    # Or specify output directory
    call_in_bluesky_event_loop(device.class_from_instance('/path/to/output'))


Each node is written to a file of its own, named after the node class, which is
named after the ``equipment_id`` of the node. The default output directory is
``secop_ophyd_devs/`` in the current working directory. Use a directory that holds
only generated files: its ``__init__.py`` is overwritten, and imports a class from
every Python file in the directory.

The generated code will look similar to the example below, with signals annotated with
their types, and commands annotated with their argument and result types. Enums are
generated for parameters with the SECoP enum type.

The class of a module is named after the last part of its ``implementation``
property, or after the module if it has none. Modules with the same implementation share one class. Enum classes are
named after the module class and the parameter. If the modules sharing a class have
enums with different members, the members are merged, and the enum class is derived
from ``SupersetEnum`` instead of ``StrictEnum``.

.. code-block:: python

    from typing import Annotated as A

    from ophyd_async.core import SignalR, SignalRW, SignalW, StandardReadableFormat as Format, StrictEnum

    from numpy import ndarray

    from secop_ophyd.devices import ParameterMemberType as ParamMemberT, ParameterType as ParamT, PropertyType as PropT, SECoPMoveableDevice, SECoPNodeDevice


    class Cryostat_Status_0_Enum(StrictEnum):
        """status.0 enum for `Cryostat`."""

        IDLE = "IDLE"
        WARN = "WARN"
        BUSY = "BUSY"
        ERROR = "ERROR"


    class Cryostat_Mode_Enum(StrictEnum):
        """mode enum for `Cryostat`."""

        RAMP = "ramp"
        PID = "pid"
        OPENLOOP = "openloop"


    class Cryostat(SECoPMoveableDevice[float]):
        """A simulated cc cryostat with heat-load, specific heat for the sample and a temperature dependent heat-link between sample and regulation."""

        # Module Properties
        group: A[SignalR[str], PropT()]
        description: A[SignalR[str], PropT()]
        meaning_function: A[SignalR[str], PropT()]
        meaning_importance: A[SignalR[int], PropT()]
        implementation: A[SignalR[str], PropT()]
        interface_classes: A[SignalR[ndarray], PropT()]
        features: A[SignalR[ndarray], PropT()]

        # Module Parameters
        value: A[SignalR[float], ParamT(), Format.HINTED_SIGNAL]  # regulation temperature; Unit: (K)
        status_0: A[SignalR[Cryostat_Status_0_Enum], ParamMemberT("status", "0")]  # current status of the module
        status_1: A[SignalR[str], ParamMemberT("status", "1")]  # current status of the module
        target: A[SignalRW[float], ParamT(), Format.HINTED_SIGNAL]  # target temperature; Unit: (K)
        ramp: A[SignalRW[float], ParamT()]  # ramping speed of the setpoint; Unit: (K/min)
        setpoint: A[SignalR[float], ParamT()]  # current setpoint during ramping else target; Unit: (K)
        mode: A[SignalRW[Cryostat_Mode_Enum], ParamT()]  # mode of regulation
        maxpower: A[SignalRW[float], ParamT()]  # Maximum heater power; Unit: (W)
        heater: A[SignalR[float], ParamT()]  # current heater setting; Unit: (%)
        heaterpower: A[SignalR[float], ParamT()]  # current heater power; Unit: (W)
        pid_0: A[SignalR[float], ParamMemberT("pid", "0")]  # regulation coefficients
        pid_1: A[SignalR[float], ParamMemberT("pid", "1")]  # regulation coefficients
        pid_2: A[SignalR[float], ParamMemberT("pid", "2")]  # regulation coefficients
        pid: A[SignalW[ndarray], ParamT()]  # regulation coefficients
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


.. note::

    Annotations for signals include:

    - **Signal type** (e.g., ``SignalR``, ``SignalRW``, ``SignalW``)
    - **Signal data type** (e.g., ``float``, ``str``, see `SignalDatatype <https://blueskyproject.io/ophyd-async/main/_api/ophyd_async/ophyd_async.core.html#ophyd_async.core.SignalDatatype>`_)
    - **Format** declares if the signal represents a **read** or a **config** signal (`StandardReadableFormat <https://blueskyproject.io/ophyd-async/main/_api/ophyd_async/ophyd_async.core.html#ophyd_async.core.StandardReadableFormat>`_)
    - **SECoP attribute type** ``ParamT`` for a SECoP parameter (data is dynamic at runtime), ``ParamMemberT`` for one member of a struct or tuple parameter, or ``PropT`` for a SECoP property (static metadata)




Using Generated Classes
~~~~~~~~~~~~~~~~~~~~~~~

.. code-block:: python

    # Import generated classes -- each node is written to its own file,
    # named after the node class, inside secop_ophyd_devs/, which is an
    # importable package
    from secop_ophyd_devs import Cryo_7_frappy_demo

    # Instantiate the device using the generated class
    with init_devices():
        cryo_node = Cryo_7_frappy_demo('localhost:10800')

    # Now you have autocompletion!
    cryo_node.cryo.value  # after 'cryo_node.cryo.', the IDE shows: value, target, ramp, ...



.. warning::

   Regenerate class files whenever the static metadata of a SEC node changes!
   This can happen on every new connection to a SEC node. If a generated class does
   not fit the node any more, connecting raises an error.




Best Practices
--------------

Connection Management
~~~~~~~~~~~~~~~~~~~~~

Create devices inside the ``init_devices()`` context manager. A device that is
created outside of it is not connected, and cannot be used:

.. code-block:: python

    # In scripts and notebooks, after the RunEngine has been created
    with init_devices():
        device = SECoPNodeDevice('localhost:10800')

    # In async code, no RunEngine is needed
    async def connect():
        async with init_devices():
            device = SECoPNodeDevice('localhost:10800')
        return device


Advanced Topics
---------------

Testing Plans without a SEC Node
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

A generated device class can be connected in the mock mode of ophyd-async, which
does not contact the SEC node. A move then reaches its target at once:

.. code-block:: python

    with init_devices(mock=True):
        cryo_node = Cryo_7_frappy_demo('localhost:10800', name='cryo_node')

A plain ``SECoPNodeDevice`` has no modules in mock mode, because they are only known
from the description of the SEC node.

Mixed Device Ecosystems
~~~~~~~~~~~~~~~~~~~~~~~

Use SECoP devices alongside EPICS, Tango, or other protocols. This example needs
the EPICS support of ophyd-async (``pip install "ophyd-async[ca]"``):

.. code-block:: python

    from bluesky.plan_stubs import mv
    from bluesky.plans import scan
    from ophyd_async.epics.motor import Motor

    # Mix different device types
    with init_devices():
        cryo_node = SECoPNodeDevice('localhost:10800')
        motor = Motor('XF:31IDA-OP{Tbl-Ax:X1}Mtr')

    # Use together in plans
    RE(mv(cryo_node.cryo, 300))
    RE(scan([cryo_node.cryo], motor, 0, 10, 11))


Further Resources
-----------------

- `SECoP Specification <https://sampleenvironment.github.io/secop-site/>`_
- `Ophyd-async Documentation <https://blueskyproject.io/ophyd-async/>`_
- `Bluesky Documentation <https://blueskyproject.io/bluesky/>`_
- `Frappy (SECoP Framework) <https://github.com/SampleEnvironment/frappy>`_
