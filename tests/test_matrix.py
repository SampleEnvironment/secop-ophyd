"""The SECoP datatype 'matrix', which frappy does not know: parsing its
datainfo, decoding and encoding values, and its numpy and command types."""

from base64 import b64decode

import numpy as np
import pytest
from frappy.datatypes import StructOf, get_datatype
from frappy.errors import RangeError, WrongTypeError

from secop_ophyd.datatypes import SECoPdtype, command_result_python_type
from secop_ophyd.datatypes.matrix import MatrixType, is_matrix, sample_shape

SPECTRA = {
    "type": "matrix",
    "elementtype": "<f8",
    "names": ["dim0", "sample"],
    "maxlen": [2, 100],
}


def test_get_datatype_knows_matrix():
    matrix = get_datatype(SPECTRA)

    assert is_matrix(matrix)
    assert matrix.export_datatype() == SPECTRA
    # one sample: the dimensions before the last, slowest-varying first
    assert sample_shape(matrix) == [2]
    assert sample_shape(MatrixType("<i8", ["sample"], [5])) == []


def test_matrix_value_round_trip():
    matrix = get_datatype(SPECTRA)
    # three samples of two numbers each
    samples = np.arange(6.0).reshape(3, 2)

    exported = matrix.export_value(samples)

    # 'len' lists the fastest-varying dimension first
    assert exported["len"] == [2, 3]
    imported = matrix.import_value(exported)
    np.testing.assert_array_equal(imported, samples)
    assert imported.dtype == np.dtype("<f8")


def test_matrix_wire_value():
    # three samples of two numbers each; the fastest-varying dimension is
    # listed first, so the blob holds the samples one after the other
    matrix = MatrixType("<i2", ["dim0", "sample"], [2, 10])
    blob = "AQACAAMABAAFAAYA"
    wire = {"len": [2, 3], "blob": blob}

    assert b64decode(blob) == bytes([1, 0, 2, 0, 3, 0, 4, 0, 5, 0, 6, 0])
    np.testing.assert_array_equal(matrix.import_value(wire), [[1, 2], [3, 4], [5, 6]])
    assert matrix.export_value([[1, 2], [3, 4], [5, 6]]) == wire


def test_matrix_big_endian():
    matrix = MatrixType(">i4", ["sample"], [4])
    exported = matrix.export_value([1, 2, 3])
    assert np.frombuffer(b64decode(exported["blob"]), ">i4").tolist() == [1, 2, 3]
    assert matrix.import_value(exported).tolist() == [1, 2, 3]


def test_matrix_empty():
    matrix = get_datatype(SPECTRA)
    exported = matrix.export_value(np.empty((0, 2)))
    assert exported == {"len": [2, 0], "blob": ""}
    assert matrix.import_value(exported).shape == (0, 2)


@pytest.mark.parametrize(
    "value, error",
    [
        ([1, 2], WrongTypeError),
        ({"len": [2], "blob": ""}, WrongTypeError),
        ({"len": [2, 1], "blob": "AAAA"}, WrongTypeError),
        ({"len": [2, 101], "blob": ""}, RangeError),
        ({"len": [2, 1], "blob": "not base64!"}, WrongTypeError),
    ],
)
def test_matrix_import_errors(value, error):
    with pytest.raises(error):
        get_datatype(SPECTRA).import_value(value)


def test_matrix_numpy_dtype():
    secop_dtype = SECoPdtype(get_datatype(SPECTRA))

    datakey = secop_dtype.get_datakey()
    assert datakey["dtype"] == "array"
    assert datakey["dtype_numpy"] == "<f8"
    assert datakey["shape"] == [100, 2]
    assert secop_dtype.np_datatype is np.ndarray

    secop_dtype.update_dtype(np.zeros((3, 2)))
    assert secop_dtype.get_datakey()["shape"] == [3, 2]
    assert command_result_python_type(get_datatype(SPECTRA)) is np.ndarray


def test_struct_with_matrix_member():
    # like the reply of get_data_since; the matrix can be far too large for a
    # numpy dtype of its maximum shape
    struct = get_datatype(
        {
            "type": "struct",
            "members": {
                "start": {"type": "int", "min": 0, "max": 10**9},
                "data": {
                    "type": "matrix",
                    "elementtype": "<i8",
                    "names": ["sample"],
                    "maxlen": [10**9],
                },
            },
        }
    )
    assert isinstance(struct, StructOf)
    secop_dtype = SECoPdtype(struct)

    value = struct.import_value(
        {"start": 4, "data": MatrixType("<i8", ["sample"], [9]).export_value([7, 8])}
    )
    converted = secop_dtype.secop2val(value)

    assert converted["start"] == 4
    np.testing.assert_array_equal(converted["data"], [7, 8])
