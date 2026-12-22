Getting Started
===============

Installation
------------

Install secop-ophyd using pip:

.. code-block:: bash

    pip install secop-ophyd

For development, clone the repository and install it with its development
dependencies, using `uv <https://docs.astral.sh/uv/>`_:

.. code-block:: bash

    git clone https://github.com/SampleEnvironment/secop-ophyd.git
    cd secop-ophyd
    uv sync

Prerequisites
-------------

SECoP-Ophyd integrates SECoP (Sample Environment Communication Protocol) devices with the Bluesky
experiment orchestration framework. Before using this package, you should have:

- A SEC node (hardware device or simulation) accessible over the network
- Basic familiarity with `Bluesky <https://blueskyproject.io/>`_ and `Ophyd-async <https://blueskyproject.io/ophyd-async/>`_
- Python 3.11 or later

Quick Start
-----------

Here's a minimal example to get you started:

.. code-block:: python

    from bluesky import RunEngine
    from ophyd_async.core import init_devices
    from secop_ophyd.devices import SECoPNodeDevice

    # Create a run engine
    RE = RunEngine({})

    # Connect to a SEC node at localhost:10800
    with init_devices():
        node = SECoPNodeDevice('localhost:10800')

    # The device tree is now automatically built from introspecting the SEC node description.
    # Show the modules of the node (and its properties), with their device types:
    print({name: type(child).__name__ for name, child in node.children()})

Key Concepts
------------

SEC Nodes and Modules
~~~~~~~~~~~~~~~~~~~~~~~

A **SEC node** (Sample Environment Control node) is the server that speaks SECoP. It can represent any number of hardware devices or services. Each node contains one or more
**modules**, which are individual functional units (e.g., a temperature controller, a pressure sensor).

SECoPNodeDevice
~~~~~~~~~~~~~~~

The :class:`~secop_ophyd.devices.node.SECoPNodeDevice` class is the main entry point for creating
ophyd-async devices from SEC nodes. It:

- Connects to a SEC node via its host name or IP address, and port
- Automatically builds the device tree from the node's description
- Creates ophyd-async devices for the modules, and signals for their parameters
- Exposes SECoP commands as ophyd-async ``Command`` devices

Ophyd Device from introspection
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

SECoP-Ophyd devices are **dynamically
generated** at connection time, by introspecting the SEC node's metadata. This means:

- No manual device class definition is needed
- The device structure matches the structure defined in the SEC node
- Changes to the SEC node are picked up when a new device is created. If the
  description changes while a device is connected, create the device again

However, for better development experience with type hints and autocompletion, you can generate
declarative device class files (see :ref:`user guide section <class-file-generation>`).

Next Steps
----------

- Follow the :doc:`tutorial` for a complete walkthrough
- Read the :doc:`user_guide` for detailed usage patterns
- Check the :doc:`reference` for API documentation
