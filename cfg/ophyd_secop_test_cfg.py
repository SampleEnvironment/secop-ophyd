#####################################################################
# Python version of frappy config
#####################################################################
import os
import sys

from frappy.core import EnumType

# Get project root from environment variable
project_root = os.environ.get("FRAPPY_PROJECT_ROOT")

# If project_root is provided and it's a valid directory, add it to sys.path
if project_root and os.path.isdir(project_root):
    if project_root not in sys.path:
        sys.path.insert(0, project_root)


Node(
    "ophyd_secop.frappy.demo",
    "short description\n\n"
    "This is a very long description providing all the gory details "
    "about the stuff we are describing.",
    "tcp://10771",
    more="blub",
)

Mod(
    "str_test",
    "frappy_modules.ophyd_secop_test_modules.Test_Mod_str",
    "test module for reading String signals in Bluesky RE",
    group="test",
    value="blah",
)


Mod(
    "struct_of_arrays",
    "frappy_modules.ophyd_secop_test_modules.Test_Struct_of_arrays",
    "module for testing struct of arrays",
    value={
        "ints": [1, 2, 3, 4, 5],
        "strings": ["aaaa", "aaaaa", "aaaa", "aaa", "aa"],
        "floats": [1.1, 2.2, 4.3, 6.4, 7.5],
    },
    writable_strct_of_arr={
        "ints": [1, 2, 3, 4, 5],
        "strings": ["aaaa", "aaaaa", "aaaa", "aaa", "aa"],
        "floats": [1.1, 2.2, 4.3, 6.4, 7.5],
    },
)


Mod(
    "nd_arr",
    "frappy_modules.ophyd_secop_test_modules.Test_ND_arrays",
    "module for testing multidimensional arrays",
    value=[
        [1, 1, 1, 1, 1],
        [1, 1, 1, 1, 1],
        [1, 1, 1, 1, 1],
        [1, 1, 1, 1, 1],
        [1, 1, 1, 1, 1],
    ],
    arr3d=[[[0] * 5 for _ in range(5)] for _ in range(5)],
)

Mod(
    "primitive_arrays",
    "frappy_modules.ophyd_secop_test_modules.OPHYD_test_primitive_arrays",
    "simulated hardware for testing handling of arays of primitives",
    value=10.3,
    plotly={"data": [{"y": [1, 2, 3, 4]}], "layout": {"title": "A Plotly Graph"}},
)


Mod(
    "variable_arrays",
    "frappy_modules.ophyd_secop_test_modules.OPHYD_test_variable_arrays",
    "simulated hardware for testing arrays whose length is not fixed",
)


Mod(
    "ophy_struct",
    "frappy_modules.ophyd_secop_test_modules.OPYD_test_struct",
    "simulated hardware for testing ophyd struct behavior" "also tuples",
    group="very important/stuff",
    # jitter=0.1,
    p_start=5,
    looptime=1,
    value={"x": 10, "y": 10, "z": 10, "color": "blue"},
    target={"x": 10, "y": 10, "z": 10, "color": "blue"},
    nested_struct={
        "number": 5,
        "string": "blablalbla",
        "tupl": [1, 1, 1],
        "pos_struct": {"x": 5, "y": 10, "z": 15, "col": "green", "enum": 1},
    },
    tuple_param=(5, 5, 5, "green"),
    # ramp=6,
    # maxpower=20.0,
    # heater=4.1,
    # mode='pid',
    # tolerance=0.1,
    # window=30,
    # timeout=900,
    # p = Param(40, unit='%/K'),  # in case 'default' is the first arg, we can omit 'default='
    # i = 10,
    # d = 2,
    # pid = Group('p', 'i', 'd'),
    # pollinterval = Param(export=False),
    # value = Param(unit = 'K', test = 'customized value'),
)


class GasEnum(EnumType):
    def __init__(self, gas_names):
        gas_dict = {name: idx for idx, name in enumerate(gas_names)}
        super().__init__(**gas_dict)


Mod(
    "enum1",
    "frappy_modules.ophyd_secop_test_modules.Test_Enum",
    "test module for enum codegen testing",
    group="test",
    meaning=("flowrate", 20),
    value=1,
    gas_type=Param(
        description="gaslist of MFC",
        datatype=GasEnum(["AR", "N2", "H2"]),
    ),
)


Mod(
    "enum2",
    "frappy_modules.ophyd_secop_test_modules.Test_Enum",
    "test module for enum codegen testing",
    group="test",
    value=1,
    gas_type=Param(
        description="gaslist of MFC",
        datatype=GasEnum(["AR", "N2", "H2", "CO2"]),
    ),
)
