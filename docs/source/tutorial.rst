Tutorial: Gas Dosing Demo
=========================

This tutorial demonstrates SECoP-Ophyd with the simulated sample environment of a
catalysis experiment. We'll walk through connecting to SEC nodes, generating device classes,
and building complex experimental plans.

Demo Setup
----------

The demo uses Docker containers running simulated SEC nodes. It needs a Linux
machine with ``make``, ``uv`` and Docker with the compose plugin. Clone the
`secop-sim <https://codebase.helmholtz.cloud/rock-it-secop/secop-sim>`_ demo
repository and start the simulation in it with:

.. code-block:: bash

    make sim      # Create the Python environment and start the SEC nodes
    make frappy   # The same, and open the Frappy GUI
    make stop     # Stop the SEC nodes when you are finished

Run the code of this tutorial with the Python environment in ``.venv``.

This tutorial uses two of its SEC nodes:

- **gas_dosing** on port 10801 - Mass flow controllers for different gases
- **reactor_cell** on port 10802 - Temperature regulation and monitoring

The notebook in the demo repository also covers the other nodes: gas analysis,
sample changer and an abstraction layer for the gas supply.

Setting Up the Run Engine
--------------------------

First, we set up the Bluesky Run Engine with standard callbacks:

.. code-block:: python

    from bluesky import RunEngine
    import bluesky.plan_stubs as bps
    from bluesky.plan_stubs import rd
    from bluesky.plans import scan
    from bluesky.preprocessors import run_decorator
    from bluesky.callbacks.best_effort import BestEffortCallback
    from bluesky.utils import ProgressBarManager
    from bluesky.log import config_bluesky_logging

    from ophyd_async.core import init_devices
    from secop_ophyd.devices import SECoPNodeDevice

    # Configure logging
    config_bluesky_logging(level='WARNING')

    # Create Run Engine. With call_returns_result, RE(plan) returns a result
    # object, whose plan_result is the return value of the plan
    RE = RunEngine({}, call_returns_result=True)

    # Add Best Effort Callback for live plotting and table display
    bec = BestEffortCallback()
    RE.subscribe(bec)

    # Add progress bar for long-running plans
    RE.waiting_hook = ProgressBarManager()
    RE.ignore_callback_exceptions = False

    # Add metadata to all runs
    RE.md["investigation_id"] = "demo_experiment_001"

Connecting to SEC Nodes
--------------------------

The :class:`~secop_ophyd.devices.node.SECoPNodeDevice` automatically builds the device tree
from the node's description upon connection:

.. code-block:: python

    with init_devices():
        gas_dosing_introspected = SECoPNodeDevice('localhost:10801')
        reactor_cell_introspected = SECoPNodeDevice('localhost:10802')

The devices log to ``.secop-ophyd/`` in the current working directory, see the
:doc:`user_guide`.

The ``init_devices()`` context manager is part of ophyd-async and ensures proper
connection. Learn more about `device connection strategies
<https://blueskyproject.io/ophyd-async/main/explanations/device-connection-strategies.html>`_.

Generating Class Files for Type Hints
--------------------------------------

While SECoP-Ophyd devices work immediately after connection, generating class files provides:

- **Type hints** for IDE autocompletion
- **Documentation** of device structure
- **Better development experience** when writing plans

``class_from_instance()`` is a coroutine. From synchronous code (e.g. a script or
IPython session using the RunEngine), run it on the bluesky event loop:

.. code-block:: python

    from bluesky.run_engine import call_in_bluesky_event_loop

    call_in_bluesky_event_loop(gas_dosing_introspected.class_from_instance())
    call_in_bluesky_event_loop(reactor_cell_introspected.class_from_instance())

Inside async code, simply ``await gas_dosing_introspected.class_from_instance()``.

This writes one file per SEC node into ``secop_ophyd_devs/`` in your current working
directory, ``Sim_gas_dosing.py`` and ``Sim_reactor_cell.py``, named after the generated node
class. The name of the class comes from the ``equipment_id`` of the node. An ``__init__.py`` is also (re)generated there, making the directory an importable
package that re-exports every generated node class. Regenerating always fully overwrites
that node's file. You can specify a custom output directory, which should hold only generated files:

.. code-block:: python

    call_in_bluesky_event_loop(
        gas_dosing_introspected.class_from_instance('/path/to/output/directory')
    )


Each generated class file contains declarative device definitions that match the
structure of the SEC node. Signals are annotated with their types, and commands
with the types of their argument and result.

.. warning::

    Regenerate class files whenever the SEC node structure changes (e.g., after
    firmware updates or configuration modifications).

Using the Generated Classes
----------------------------

Import the generated classes and instantiate your devices from the generated class definitions:

.. code-block:: python

    from secop_ophyd_devs import Sim_gas_dosing, Sim_reactor_cell

    # once the class files are generated, instantiate your devices using them
    with init_devices():
        gas_dosing = Sim_gas_dosing('localhost:10801')
        reactor_cell = Sim_reactor_cell('localhost:10802')


Now your IDE will provide autocompletion and type checking for all device attributes.

Basic Device Usage
------------------

SECoP-Ophyd devices work like any other ophyd-async device in Bluesky plans:

Setting Parameters
~~~~~~~~~~~~~~~~~~

.. code-block:: python

    # Set the temperature ramp rate to 500 °C/min
    RE(bps.mv(reactor_cell.temperature_reg.ramp, 500))

Scanning
~~~~~~~~

.. code-block:: python

    # Scan the heater from 25 to 100 °C in 4 steps, and read the temperature at the sample
    RE(scan([reactor_cell.temperature_sam],
            reactor_cell.temperature_reg,
            25, 100, 4))

Reading Values
~~~~~~~~~~~~~~

.. code-block:: python

    def read_temperature():
        temp = yield from rd(reactor_cell.temperature_sam.value)
        print(f"Current temperature: {temp}°C")
        return temp

    RE(read_temperature())

SECoP Commands
--------------

SECoP commands are special operations implemented on the SEC node. In SECoP-Ophyd,
they are ophyd-async ``Command`` devices, which plans call with the ``bps.execute``
plan stub.

Understanding Command Signatures
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Commands can have an argument and a return value. The generated class file shows how a
command is called:

.. code-block:: python

    test_cmd: Command[[dict[str, Any]], int]
    """testing with ophyd secop integration

    Call as: test_cmd.execute(*, name: str, id: int, sort: bool, wait_for_idle: bool = False) -> int
    """

The argument of this command is a SECoP struct. Its members 'name' (str), 'id' (int) and
'sort' (bool) are passed as keyword arguments. The command returns an integer.

Using Commands
~~~~~~~~~~~~~~

.. code-block:: python

    mfc = gas_dosing.massflow_contr1

    def run_command_example():
        status = yield from bps.execute(
            mfc.test_cmd, group='cmd', wait=True, name='test', id=245, sort=True
        )
        print(f"Command returned: {status.result()}")

    RE(run_command_example())

Waiting for Completion
~~~~~~~~~~~~~~~~~~~~~~

SECoP commands return immediately. If an operation takes time, the module
communicates this via a BUSY state. ``test_cmd`` sets the mass flow controller to a
random target, which takes a few seconds to reach. To wait for that, wait until the module
is IDLE again:

.. code-block:: python

    import asyncio

    def wait_for_completion():
        yield from bps.execute(
            mfc.test_cmd, group='cmd', wait=True, name='test', id=245, sort=True
        )
        (task,) = yield from bps.wait_for(
            [lambda: asyncio.wait_for(mfc.wait_for_idle(), timeout=60)]
        )
        # raises an error if the wait has failed or timed out
        task.result()
        print("The module is no longer BUSY")

    RE(wait_for_completion())

For operations of less than 10 seconds, the argument ``wait_for_idle=True`` of the command
does the same.

Error Handling
~~~~~~~~~~~~~~

If a command fails, for example because of an invalid argument, the plan ends with a
``FailedStatus``. Its cause is the error of the SEC node:

.. code-block:: python

    from bluesky.utils import FailedStatus

    try:
        RE(bps.execute(
            mfc.test_cmd, group='cmd', wait=True, name='bad_name', id=245, sort=True
        ))
    except FailedStatus as e:
        print(f"Command failed: {e.__cause__!r}")

Advanced Example: Catalysis Experiment
---------------------------------------

This example demonstrates a fictional catalysis experiment with temperature ramping
and gas switching.

Defining Gas Mixtures
~~~~~~~~~~~~~~~~~~~~~

.. code-block:: python

    # Gas flows in mln/min for each mass flow controller
    # Format: (MFC1, MFC2, MFC3) = (N2, H2, CO)
    gas_flows = {
        "N2": (30, 0, 0),
        "H2": (0, 15, 0),
        "CO": (0, 0, 5),
        "Off": (0, 0, 0)
    }

Gas Setting Plan
~~~~~~~~~~~~~~~~

.. code-block:: python

    def set_gas(mfc_tuple):
        """Set mass flow controllers to specified values."""
        yield from bps.mv(
            gas_dosing.massflow_contr1, mfc_tuple[0],
            gas_dosing.massflow_contr2, mfc_tuple[1],
            gas_dosing.massflow_contr3, mfc_tuple[2],
        )
        print(f"Gas set to {mfc_tuple}")

Temperature Ramping with Data Collection
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

``bps.one_shot`` records one event. It needs an open run, so this plan and the next one
only work inside a plan that opens one, such as the complete experiment below.

.. code-block:: python

    def ramp(gas_sel, temp_setpoint, temp_ramp, interval=10):
        """
        Ramp to target temperature while continuously acquiring data.

        Parameters
        ----------
        gas_sel : str
            Gas selection ('N2', 'H2', 'CO', 'Off')
        temp_setpoint : float
            Target temperature in °C
        temp_ramp : float
            Ramp rate in °C/min
        interval : int
            Seconds between data acquisitions
        """
        # Set ramp rate
        yield from bps.mv(reactor_cell.temperature_reg.ramp, temp_ramp)

        # Set gas atmosphere
        print(f"Setting gas to {gas_sel}")
        yield from set_gas(gas_flows[gas_sel])

        # Start temperature change
        print(f"Ramping to {temp_setpoint} °C at {temp_ramp} °C/min")
        complete_status = yield from bps.abs_set(
            reactor_cell.temperature_reg, temp_setpoint, group='ramp'
        )

        # Acquire data while ramping
        while not complete_status.done:
            yield from bps.one_shot([
                reactor_cell.temperature_reg,
                reactor_cell.temperature_sam
            ])
            yield from bps.sleep(interval)

        # Raises an error if the ramp has failed
        yield from bps.wait('ramp')

        # Show the temperature reached
        temp = yield from rd(reactor_cell.temperature_reg.value)
        print(f"Temperature achieved: {temp} °C")

Dwell Plan
~~~~~~~~~~

.. code-block:: python

    import time

    def dwell(gas_sel, dwell_time, interval=10):
        """
        Hold at current temperature with specified gas for given time.

        Parameters
        ----------
        gas_sel : str
            Gas selection ('N2', 'H2', 'CO', 'Off')
        dwell_time : int
            Dwell time in seconds
        interval : int
            Seconds between data acquisitions
        """
        # Set gas
        print(f"Setting gas to {gas_sel}")
        yield from set_gas(gas_flows[gas_sel])

        # Dwell with continuous acquisition
        end = time.monotonic() + dwell_time
        while time.monotonic() < end:
            yield from bps.one_shot([
                reactor_cell.temperature_reg,
                reactor_cell.temperature_sam
            ])
            yield from bps.sleep(interval)

Complete Catalysis Experiment
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. code-block:: python

    def catalysis_experiment():
        """Complete catalysis experiment with multiple ramps and dwells."""

        md = {
            'sample': 'sample_5',
            'operator': 'HZB',
            'experiment_type': 'catalysis'
        }

        @run_decorator(md=md)
        def inner_plan():
            # N2 purge at low temperature
            yield from ramp(gas_sel='N2', temp_setpoint=35, temp_ramp=60)
            yield from dwell(gas_sel='N2', dwell_time=60)

            # H2 reduction at elevated temperature
            yield from ramp(gas_sel='H2', temp_setpoint=125, temp_ramp=60)
            yield from dwell(gas_sel='H2', dwell_time=60)

            # CO exposure while cooling
            yield from ramp(gas_sel='CO', temp_setpoint=35, temp_ramp=60)
            yield from dwell(gas_sel='Off', dwell_time=60)

        return (yield from inner_plan())

    # Execute the experiment
    RE(catalysis_experiment())
