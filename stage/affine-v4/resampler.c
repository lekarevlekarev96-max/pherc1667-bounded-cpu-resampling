/* Independent raw Zarr slice reader helpers and trilinear resampler. */
#include <stddef.h>
#include <stdint.h>
#include <string.h>
#include <math.h>

void volreg_kernel(const double *,size_t,unsigned,const double *,const double *,double *);

void copy_chunk(const unsigned char *chunk, const int *tile, const int *lo, const int *hi, unsigned char *dst){
  int start[3],stop[3],dim[3];
  for(int j=0;j<3;j++){
    start[j]=tile[j]>lo[j]?tile[j]:lo[j];
    stop[j]=tile[j]+128<hi[j]?tile[j]+128:hi[j];
    dim[j]=hi[j]-lo[j];
    if(start[j]>=stop[j])return;
  }
  for(int z=start[0];z<stop[0];z++)for(int y=start[1];y<stop[1];y++){
    const unsigned char *src=chunk+((z-tile[0])*128+(y-tile[1]))*128+(start[2]-tile[2]);
    unsigned char *des=dst+((size_t)(z-lo[0])*dim[1]+(y-lo[1]))*dim[2]+start[2]-lo[2];
    memcpy(des,src,(size_t)(stop[2]-start[2]));
  }
}
size_t zeros(const unsigned char *p,size_t n){
  size_t sum=0;
  for(size_t j=0;j<n;j++)sum+=(p[j]==0);
  return sum;
}

/* Model layout: C, W are transposed (XYZ-major); outer 3x4 row-major plus
   centre X,Y,Z, scale, and bending affine 4x3 row-major. */
__attribute__((target("fma"))) static void bounded_map(const double *p,double *q,double *out,size_t n,unsigned m,
                        const double *c,const double *w,const double *f){
  for(size_t i=0;i<n;i++)for(int k=0;k<3;k++)q[3*i+k]=(p[3*i+k]-f[12+k])/f[15];
  volreg_kernel(q,n,m,c,w,out);
  for(size_t i=0;i<n;i++)for(int k=0;k<3;k++){
    const double *a=p+3*i,*b=q+3*i,*m0=f+4*k,*m1=f+16+k;
    double outer=fma(a[2],m0[2],fma(a[1],m0[1],a[0]*m0[0]))+m0[3];
    double inner=fma(b[2],m1[9],fma(b[1],m1[6],fma(b[0],m1[3],m1[0])));
    out[3*i+k]=outer+(out[3*i+k]+inner);
  }
}
void map_probes(const double *p,double *scratch,double *out,size_t n,unsigned m,
                const double *c,const double *w,const double *f){
  bounded_map(p,scratch,out,n,m,c,w,f);
}

#include <stddef.h>
#include <stdint.h>
#include <math.h>

/* Sorted borrowed pointers; no ownership of payload. For each ROI row, keep
 * addresses of only the crossing tile rows (typically 2 or 3). Metadata is
 * O(dz*dy*width_in_tiles); the resident CT payloads remain intact. */
size_t init_rows(const unsigned char **rows,const unsigned char *const *tiles,
                 const int *lo,const int *dims) {
    int t0[3],nt[3];
    for(int a=0;a<3;a++){
      t0[a]=lo[a]/128;
      nt[a]=(lo[a]+dims[a]-1)/128-t0[a]+1;
    }
    size_t empty=0;
    for(int z=0;z<dims[0];z++)for(int y=0;y<dims[1];y++) {
      int gz=z+lo[0],gy=y+lo[1];
      size_t tile_row=((size_t)(gz/128-t0[0])*nt[1]+gy/128-t0[1])*nt[2];
      size_t local_row=(size_t)((gz%128)*128+gy%128)*128;
      for(int s=0;s<nt[2];s++){
        const unsigned char *r=tiles[tile_row+s]+local_row;
        rows[((size_t)s*dims[0]+z)*dims[1]+y]=r;
        int a=s==0?lo[2]%128:0;
        int b=s==nt[2]-1?(lo[2]+dims[2]-1)%128+1:128;
        for(int i=a;i<b;i++)empty+=r[i]==0;
      }
    }
    return empty;
}

static inline __attribute__((always_inline)) double interp_inl(
    const unsigned char *const *rows,const int *dims,int ntilesx,int xoff,const double *q) {
    (void)ntilesx;
    int u[3],v[3]; double w[3][2];
    for(int k=0;k<3;k++){
      double t=q[k]<0?0:q[k]>(dims[k]-1)?(dims[k]-1):q[k];
      u[k]=(int)t;v[k]=u[k]+(u[k]<dims[k]-1);
      w[k][0]=1-(t-u[k]);w[k][1]=1-w[k][0];
    }
    unsigned x0=(unsigned)(u[2]+xoff), x1=(unsigned)(v[2]+xoff);
    size_t sm=(size_t)dims[0]*dims[1];
    const unsigned char *const *r0=rows+(size_t)(x0>>7)*sm;
    const unsigned char *const *r1=rows+(size_t)(x1>>7)*sm;
    const size_t zl=(size_t)u[0]*dims[1], zh=(size_t)v[0]*dims[1];
    size_t a[4]={zl+u[1],zl+v[1],zh+u[1],zh+v[1]};
    double acc=0;
    for(int i=0;i<4;i++){
      double wz=w[0][i>>1],wy=w[1][i&1];
      acc+=((r0[a[i]][x0&127]*wz)*wy)*w[2][0];
      acc+=((r1[a[i]][x1&127]*wz)*wy)*w[2][1];
    }
    return acc;
}
double interpolate_rows(const unsigned char *const *rows,const int *dims,int ntilesx,int xoff,const double *q) {
  return interp_inl(rows,dims,ntilesx,xoff,q);
}
void native_resample(const unsigned char *const *rows,const int *dims,const int *lo,
                     const int *origin,int n,int level_scale,unsigned m,
                     const double *c,const double *w,const double *f,float *out){
  int nx=(lo[2]+dims[2]-1)/128-lo[2]/128+1;
  int xoff=lo[2]%128;
  enum { SLAB_POINTS=2048 };
  double p[SLAB_POINTS*3], q[SLAB_POINTS*3], mapped[SLAB_POINTS*3];
  size_t total=(size_t)n*n*n;
  for(size_t start=0;start<total;start+=SLAB_POINTS){
    size_t cnt=total-start<SLAB_POINTS?total-start:SLAB_POINTS;
    for(size_t i=0;i<cnt;i++){
      size_t id=i+start;
      // Preserve same float32 lattice inputs as the upstream routine.
      p[3*i]=(float)((int)(id%n)+origin[2]);
      p[3*i+1]=(float)((int)((id/n)%n)+origin[1]);
      p[3*i+2]=(float)((int)(id/((size_t)n*n))+origin[0]);
    }
    bounded_map(p,q,mapped,cnt,m,c,w,f);
    for(size_t i=0;i<cnt;i++){
      double px[3];
      for(int j=0;j<3;j++)px[j]=(mapped[3*i+2-j]+.5)/level_scale-.5-lo[j];
      out[start+i]=(float)interp_inl(rows,dims,nx,xoff,px);
    }
  }
}
