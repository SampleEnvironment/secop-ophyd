"""The SECoP datatype ``matrix``, which frappy does not know yet.

Importing this module registers ``matrix`` with frappy's datatype registry,
so that ``frappy.datatypes.get_datatype`` can read a node description that
uses it. `secop_ophyd.AsyncFrappyClient` imports it, so a client can always
connect to such a node. A ``matrix`` type registered before (by another
package, or by a later frappy) is kept: `is_matrix` recognises it too.

A ``matrix`` value travels as ``{"len": [...], "blob": "<base64>"}``. ``len``
lists the dimensions fastest-varying first, so the numpy array of a value has
the shape ``reversed(len)``: for the sample buffers of an acquisition channel,
the samples lie along axis 0.

Specification:
https://sampleenvironment.github.io/secop-site/specification/datainfo.html#matrix-binary-multi-dimensional-matrix
"""

from __future__ import annotations

import math
import re
from base64 import b64decode, b64encode
from collections.abc import Sequence
from typing import Any

import numpy as np
from frappy.datatypes import (
    DATATYPES,
    UNLIMITED,
    ArrayOf,
    DataType,
    IntRange,
    StringType,
    shortrepr,
)
from frappy.errors import ConfigError, RangeError, WrongTypeError
from frappy.properties import Property

# endianness (< or >), kind (i, u, f) and size in bytes
ELEMENTTYPE_RE = re.compile(r"^[<>](?:[iu][1248]|f[248])$")


class MatrixType(DataType):
    """SECoP ``matrix``: a binary, multi-dimensional array of numbers.

    :param elementtype: the element type, e.g. ``"<f8"`` or ``"<i8"``
    :param names: the names of the dimensions, fastest-varying first
    :param maxlen: the maximum length of each dimension, fastest-varying first
    :param compression: a compression of the blob; SECoP defines none yet
    """

    names = Property(
        "names of the matrix dimensions, fastest-varying first",
        ArrayOf(StringType(isUTF8=True), minlen=1, maxlen=UNLIMITED),
        extname="names",
        export="always",
        mandatory=True,
    )
    maxlen = Property(
        "maximum length of each dimension, fastest-varying first",
        ArrayOf(IntRange(0, UNLIMITED), minlen=1, maxlen=UNLIMITED),
        extname="maxlen",
        export="always",
        mandatory=True,
    )
    elementtype = Property(
        "element type (< or >, i/u/f, size in bytes)",
        StringType(),
        extname="elementtype",
        export="always",
        mandatory=True,
    )
    compression = Property(
        "blob compression (SECoP defines none yet)",
        StringType(),
        extname="compression",
        default="",
    )

    def __init__(
        self,
        elementtype: str,
        names: Sequence[str],
        maxlen: Sequence[int],
        compression: str = "",
    ):
        super().__init__()
        self.dtype: np.dtype = np.dtype("<f8")
        self.set_properties(
            elementtype=elementtype,
            names=list(names),
            maxlen=list(maxlen),
            compression=compression,
        )

    def checkProperties(self):
        super().checkProperties()
        if not ELEMENTTYPE_RE.fullmatch(self.elementtype):
            raise ConfigError(f"invalid matrix elementtype {self.elementtype!r}")
        if len(self.names) != len(self.maxlen):
            raise ConfigError(
                f"matrix names ({len(self.names)}) and maxlen ({len(self.maxlen)}) "
                f"must have the same length"
            )
        if self.compression:
            raise ConfigError(f"unsupported matrix compression {self.compression!r}")
        self.dtype = np.dtype(self.elementtype)
        self.default = np.empty((0,) * len(self.names), dtype=self.dtype)

    def setProperty(self, key, value):
        super().setProperty(key, value)
        if all(k in self.propertyValues for k in ("elementtype", "names", "maxlen")):
            self.checkProperties()

    def copy(self) -> MatrixType:
        return MatrixType(
            self.elementtype, list(self.names), list(self.maxlen), self.compression
        )

    def export_datatype(self) -> dict:
        return self.get_info(type="matrix")

    def __repr__(self) -> str:
        return (
            f"MatrixType({self.elementtype!r}, {list(self.names)!r}, "
            f"{list(self.maxlen)!r})"
        )

    def __call__(self, value) -> np.ndarray:
        """Convert ``value`` (an array or nested sequences) to a numpy array of
        the element type, checking the number and lengths of its dimensions."""
        if isinstance(value, (str, bytes, bytearray, dict)):
            raise WrongTypeError(f"{shortrepr(value)} can not be converted to matrix")
        try:
            array = np.asarray(value)
        except (TypeError, ValueError) as e:
            raise WrongTypeError(
                f"{shortrepr(value)} can not be converted to matrix: {e}"
            ) from None
        if array.ndim != len(self.names):
            raise WrongTypeError(
                f"matrix expects {len(self.names)} dimensions, got {array.ndim}"
            )
        if array.dtype.kind not in "iufb":
            raise WrongTypeError(
                f"matrix elements of dtype {array.dtype} are no numbers"
            )
        if self.dtype.kind in "iu" and array.dtype.kind == "f" and array.size:
            raise WrongTypeError(
                f"can not convert floats to the integer matrix {self.elementtype!r}"
            )
        for name, length, limit in zip(self.names, reversed(array.shape), self.maxlen):
            if length > limit:
                raise RangeError(
                    f"matrix dimension {name!r} has length {length}, maximum is {limit}"
                )
        if array.dtype != self.dtype:
            if self.dtype.kind in "iu" and array.dtype.kind in "iu" and array.size:
                info = np.iinfo(self.dtype)
                if array.min() < info.min or array.max() > info.max:
                    raise RangeError(
                        f"matrix values must be between {info.min} and {info.max} "
                        f"for {self.elementtype!r}"
                    )
            array = array.astype(self.dtype)
        return array

    def export_value(self, value) -> dict:
        """``value`` as ``{"len": [...], "blob": "<base64>"}``."""
        array = np.ascontiguousarray(self(value), dtype=self.dtype)
        blob = b64encode(array.tobytes()).decode("ascii") if array.size else ""
        return {"len": [int(n) for n in reversed(array.shape)], "blob": blob}

    def import_value(self, value) -> np.ndarray:
        """``{"len": [...], "blob": "<base64>"}`` as a (read-only) numpy array of
        the shape ``reversed(len)``."""
        if not isinstance(value, dict) or "len" not in value or "blob" not in value:
            raise WrongTypeError("a matrix value must be an object with len and blob")
        lengths = value["len"]
        if not isinstance(lengths, (list, tuple)) or any(
            isinstance(n, bool) or not isinstance(n, int) for n in lengths
        ):
            raise WrongTypeError("matrix len must be a list of integers")
        if len(lengths) != len(self.names):
            raise WrongTypeError(
                f"matrix len has {len(lengths)} dimensions, expected {len(self.names)}"
            )
        for name, length, limit in zip(self.names, lengths, self.maxlen):
            if not 0 <= length <= limit:
                raise RangeError(
                    f"matrix dimension {name!r} has length {length}, "
                    f"must be in 0..{limit}"
                )
        blob = value["blob"]
        if not isinstance(blob, str):
            raise WrongTypeError("matrix blob must be a base64 string")
        try:
            raw = b64decode(blob, validate=True)
        except ValueError:
            raise WrongTypeError("invalid base64 in matrix blob") from None
        expected = math.prod(lengths) * self.dtype.itemsize
        if len(raw) != expected:
            raise WrongTypeError(
                f"matrix blob has {len(raw)} bytes, expected {expected}"
            )
        return np.frombuffer(raw, dtype=self.dtype).reshape(tuple(reversed(lengths)))

    def format_value(self, value, unit=True) -> str:
        array = self(value)
        return repr(array.tolist()) if unit is False else np.array2string(array)

    def compatible(self, other) -> None:
        if (
            not is_matrix(other)
            or np.dtype(self.elementtype) != np.dtype(other.elementtype)
            or len(self.names) != len(other.names)
        ):
            raise WrongTypeError("incompatible datatypes")
        for length, limit in zip(self.maxlen, other.maxlen):
            if length > limit:
                raise RangeError("incompatible datatypes")


def is_matrix(datatype: Any) -> bool:
    """Whether ``datatype`` is a SECoP ``matrix``: a `MatrixType`, or the
    matrix type of another package that registered one first."""
    if isinstance(datatype, MatrixType):
        return True
    if not isinstance(datatype, DataType):
        return False
    try:
        return datatype.export_datatype().get("type") == "matrix"
    except Exception:
        return False


def sample_shape(datatype: Any) -> list[int]:
    """The shape of one element along the slowest-varying dimension of a
    matrix: of one sample of an acquisition channel. ``[]`` for a matrix of
    one dimension (scalar samples)."""
    return [int(n) for n in reversed(datatype.maxlen[:-1])]


def _matrix_from_datainfo(
    elementtype, names, maxlen, compression="", **kwds
) -> MatrixType:
    return MatrixType(elementtype, names, maxlen, compression or "")


def register_matrix_type() -> None:
    """Register ``matrix`` with frappy, unless a matrix type is registered
    already."""
    DATATYPES.setdefault("matrix", _matrix_from_datainfo)


register_matrix_type()
