#include <arm_neon.h>
#include <fcntl.h>
#include <stdio.h>
#include <stdint.h>
#include <string.h>
#include <sys/mman.h>
#include <time.h>
static double now(void){struct timespec t;clock_gettime(CLOCK_MONOTONIC,&t);return t.tv_sec+t.tv_nsec*1e-9;}
#define W 1920
#define H 1080
#define ST 3840
static uint16_t row[W] __attribute__((aligned(64)));
volatile uint32_t sink;
int main(void){
  int fd=open("/dev/fb0",O_RDONLY); const uint8_t *fb=mmap(0,ST*H,PROT_READ,MAP_SHARED,fd,0);
  static uint8_t anon[ST*H]; memset(anon,1,sizeof anon);
  const uint8_t *srcs[2]={fb,anon}; const char *nm[2]={"fb0","anon"};
  for(int s=0;s<2;s++){ const uint8_t *b=srcs[s];
   for(int m=2;m<7;m++){ double t=now(); uint16x8_t acc=vdupq_n_u16(0);
    for(int it=0;it<5;it++) for(int y=0;y<H;y+=2){ const uint16_t *p=(const uint16_t*)(b+(size_t)y*ST);
      if(m==0){ for(int x=0;x<W;x+=16){uint16x8x2_t v=vld2q_u16(p+x); acc=vaddq_u16(acc,vaddq_u16(v.val[0],v.val[1]));} }
      else if(m==1){ for(int x=0;x<W;x+=32){uint16x8x4_t v=vld1q_u16_x4(p+x); acc=vaddq_u16(acc,vaddq_u16(vaddq_u16(v.val[0],v.val[1]),vaddq_u16(v.val[2],v.val[3])));} }
      else if(m==2){ memcpy(row,p,W*2); for(int x=0;x<W;x+=16){uint16x8x2_t v=vld2q_u16(row+x); acc=vaddq_u16(acc,vaddq_u16(v.val[0],v.val[1]));} }
      else if(m==4){ const uint8_t *q=(const uint8_t*)p; uint8_t *d=(uint8_t*)row; for(int x=0;x<W*2;x+=128){ __asm__ volatile("ldp q0,q1,[%0]\n ldp q2,q3,[%0,#32]\n ldp q4,q5,[%0,#64]\n ldp q6,q7,[%0,#96]\n stp q0,q1,[%1]\n stp q2,q3,[%1,#32]\n stp q4,q5,[%1,#64]\n stp q6,q7,[%1,#96]"::"r"(q+x),"r"(d+x):"v0","v1","v2","v3","v4","v5","v6","v7","memory"); } for(int x=0;x<W;x+=16){uint16x8x2_t v=vld2q_u16(row+x); acc=vaddq_u16(acc,vaddq_u16(v.val[0],v.val[1]));} }
      else if(m==5){ const uint8_t *q=(const uint8_t*)p; uint8_t *d=(uint8_t*)row; for(int x=0;x<W*2;x+=128){ __asm__ volatile("ldnp q0,q1,[%0]\n ldnp q2,q3,[%0,#32]\n ldnp q4,q5,[%0,#64]\n ldnp q6,q7,[%0,#96]\n stp q0,q1,[%1]\n stp q2,q3,[%1,#32]\n stp q4,q5,[%1,#64]\n stp q6,q7,[%1,#96]"::"r"(q+x),"r"(d+x):"v0","v1","v2","v3","v4","v5","v6","v7","memory"); } for(int x=0;x<W;x+=16){uint16x8x2_t v=vld2q_u16(row+x); acc=vaddq_u16(acc,vaddq_u16(v.val[0],v.val[1]));} }
      else if(m==6){ const uint8_t *q=(const uint8_t*)p; uint8_t *d=(uint8_t*)row; for(int x=0;x<W*2;x+=64){ __asm__ volatile("ldp q0,q1,[%0]\n ldp q2,q3,[%0,#32]\n stp q0,q1,[%1]\n stp q2,q3,[%1,#32]"::"r"(q+x),"r"(d+x):"v0","v1","v2","v3","memory"); } for(int x=0;x<W;x+=16){uint16x8x2_t v=vld2q_u16(row+x); acc=vaddq_u16(acc,vaddq_u16(v.val[0],v.val[1]));} }
      else { for(int x=0;x<W;x+=64){uint16x8x4_t v=vld1q_u16_x4(p+x),u=vld1q_u16_x4(p+x+32); acc=vaddq_u16(acc,vaddq_u16(vaddq_u16(v.val[0],u.val[3]),vaddq_u16(v.val[2],u.val[1])));} }
    }
    sink=vgetq_lane_u16(acc,0); printf("%s m%d %.2f ms/frame(half rows)\n",nm[s],m,(now()-t)/5*1000);}
  } return 0;}
