"""Fusion design search package.

Each search runs many worker processes; by default every one of them would reserve OpenBLAS/OpenMP buffers for all
CPU threads (16 here), which exhausted Windows' commit memory (~40 GB for ~50 processes). One BLAS thread per process
is right anyway: the parallelism is across simulations, not inside numpy.
"""
import os as _os

for _v in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS"):
    _os.environ.setdefault(_v, "1")
