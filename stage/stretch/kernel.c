/* Experimental Vesuvius deformable spline backend. No OpenMP or hidden workers. */
#include <stddef.h>
#include <math.h>
#if defined(__x86_64__) && (defined(__GNUC__) || defined(__clang__))
#include <immintrin.h>
#define AVX_IMPL 1
#endif

#ifdef AVX_IMPL
__attribute__((target("avx512f,fma")))
static void kernel_avx(const double *restrict p, size_t n,
 unsigned m, const double *restrict c, const double *restrict w,
 double *restrict out) {
  const size_t width=m&~7u;
  for(size_t i=0;i<n;++i){
    const double x=p[3*i],y=p[3*i+1],z=p[3*i+2];
    __m512d X=_mm512_set1_pd(x), Y=_mm512_set1_pd(y), Z=_mm512_set1_pd(z);
    __m512d a=_mm512_setzero_pd(), b=a, v=a;
    for(size_t j=0;j<width;j+=8){
       __m512d dx=_mm512_sub_pd(X,_mm512_loadu_pd(c+j));
       __m512d dy=_mm512_sub_pd(Y,_mm512_loadu_pd(c+m+j));
       __m512d dz=_mm512_sub_pd(Z,_mm512_loadu_pd(c+2*m+j));
       __m512d q=_mm512_add_pd(_mm512_add_pd(_mm512_mul_pd(dx,dx),_mm512_mul_pd(dy,dy)),_mm512_mul_pd(dz,dz));
       __m512d r=_mm512_sqrt_pd(q);
       a=_mm512_fnmadd_pd(r,_mm512_loadu_pd(w+j),a);
       b=_mm512_fnmadd_pd(r,_mm512_loadu_pd(w+m+j),b);
       v=_mm512_fnmadd_pd(r,_mm512_loadu_pd(w+2*m+j),v);
    }
    double a0=_mm512_reduce_add_pd(a),b0=_mm512_reduce_add_pd(b),v0=_mm512_reduce_add_pd(v);
    for(size_t j=width;j<m;++j){
       double dx=x-c[j], dy=y-c[m+j], dz=z-c[2*m+j], r=-sqrt((dx*dx+dy*dy)+dz*dz);
       a0+=r*w[j]; b0+=r*w[m+j]; v0+=r*w[2*m+j];
    }
    out[3*i]=a0; out[3*i+1]=b0; out[3*i+2]=v0;
  }
}
#endif

int volreg_kernel_supports(void) {
#ifdef AVX_IMPL
  return !!(__builtin_cpu_supports("avx512f") && __builtin_cpu_supports("fma"));
#else
  return 0;
#endif
}
void volreg_kernel(const double *p,size_t n,unsigned m,const double *c,const double *w,double *out) {
#ifdef AVX_IMPL
  kernel_avx(p,n,m,c,w,out);
#endif
}
