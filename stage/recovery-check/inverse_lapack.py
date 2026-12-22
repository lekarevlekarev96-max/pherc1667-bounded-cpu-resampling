"""LAPACK dgesv wrapper for a 3x3 matrix; no NumPy import."""
import ctypes as C, os

def invert(M):
    path=os.environ['VOLREG_LAPACK']
    lib=C.CDLL(path)
    integer=C.c_int64
    n=integer(3)
    info=integer()
    pivot=(integer*3)()
    v=(C.c_double*9)(*(M[i][j] for j in range(3) for i in range(3)))
    output=(C.c_double*9)(1,0,0,0,1,0,0,0,1)
    ip=C.POINTER(integer);dp=C.POINTER(C.c_double)
    call=lib.scipy_dgesv_64_
    call.argtypes=[ip,ip,dp,ip,ip,dp,ip,ip];call.restype=None
    call(C.byref(n),C.byref(n),v,C.byref(n),pivot,output,C.byref(n),C.byref(info))
    if info.value:raise ValueError(f'Cannot invert affine matrix, LAPACK info={info.value}')
    linear=[[output[3*j+i] for j in range(3)] for i in range(3)]
    result=(C.c_double*3)()
    A=(C.c_double*9)(*(x for r in linear for x in r))
    b=(C.c_double*3)(*(r[3] for r in M))
    mv=lib.scipy_cblas_dgemv64_; mv.restype=None
    mv.argtypes=[C.c_int,C.c_int,integer,integer,C.c_double,dp,integer,dp,integer,C.c_double,dp,integer]
    mv(101,111,3,3,-1,A,3,b,1,0,result,1)
    return [r+[result[i]] for i,r in enumerate(linear)]
