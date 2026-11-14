// Tests the actual production byte-screen helpers plus independent ordered-double oracles.
#include "db.cpp"
#include <array>
#include <chrono>
#include <iomanip>
#include <iostream>
#include <random>
#include <sched.h>
#include <sys/mman.h>
namespace diagnostic {
constexpr size_t dim=128,k=10;
constexpr uint32_t maximum=128*254*254;
constexpr double margin=0x1p-32;
using Query=std::array<float,dim>;
using Code=std::array<int16_t,dim>;
struct Winner{double distance;int64_t pk;};
using Result=std::array<Winner,k>;
struct Less{bool operator()(const Winner&a,const Winner&b)const{return a.distance!=b.distance?a.distance<b.distance:a.pk<b.pk;}};
bool encode(const float*x,int exponent,Code&code,double&radius){
 return mvdb::exact_byte_encode_128(x,exponent,code.data(),radius);
}
struct Data{
 size_t rows;std::vector<float>horizontal;std::vector<int8_t>codes;
 int exponent=0;double radius=0;bool valid=false;
 explicit Data(size_t n):rows(n),horizontal(n*dim),codes(n*dim){}
 void prepare(){
  valid=false;radius=0;if(!mvdb::exact_simd_state_ok())return;
  double biggest=0;
  for(float x:horizontal){if(!std::isfinite(x))return;biggest=std::max(biggest,std::abs(static_cast<double>(x)));}
  exponent=0;
  if(biggest!=0){int e;std::frexp(biggest,&e);exponent=e-7;if(std::ldexp(biggest,-exponent)>127)++exponent;}
  for(size_t row=0;row<rows;++row){Code code;double error;if(!encode(horizontal.data()+row*dim,exponent,code,error))return;
   radius=std::max(radius,error);for(size_t d=0;d<dim;++d)codes[row*dim+d]=static_cast<int8_t>(code[d]);}
  valid=true;
 }
};
uint32_t cutoff(double w,int e,double r,double q){return mvdb::exact_byte_cutoff_128(w,e,r,q);}
__attribute__((target("avx2"),noinline)) uint32_t one_distance(const int8_t*x,const int16_t*q){return mvdb::exact_byte_l2_128(x,q);}
size_t advance(const int8_t*x,size_t rows,const int16_t*q,const uint32_t*p,size_t pos,size_t count,uint32_t limit){
 unsigned a=0,b=0;
 return mvdb::compact_advance_byte_128(x,rows,q,p,pos,count,limit,mvdb::ExactPreparedKind::Stack,a,b);
}
struct Heap {
    Result values{};
    size_t size = 0;
    size_t revision = 0;
    bool cutoff_valid = false;
    float cutoff = 0;
    void add(double distance, size_t row) {
        Winner candidate{distance, static_cast<int64_t>(row) - 5000};
        if (size < k) {
            values[size++] = candidate;
            std::push_heap(values.begin(), values.begin() + size, Less{});
        } else if (Less{}(candidate, values[0])) {
            std::pop_heap(values.begin(), values.end(), Less{});
            values.back() = candidate;
            std::push_heap(values.begin(), values.end(), Less{});
        } else return;
        ++revision;
        double square = 0;
        cutoff_valid = size == k && mvdb::exact_screen_cutoff(values[0].distance, square) &&
            mvdb::exact_float_screen_cutoff(square, dim, cutoff);
    }
    Result finish() {
        std::sort(values.begin(), values.begin() + size, Less{});
        return values;
    }
};

Result oracle(const Data &data, const Query &q, const std::vector<uint32_t> &p,
              bool filtered) {
    std::vector<Winner> all;
    const size_t count = filtered ? p.size() : data.rows;
    for (size_t index = 0; index < count; ++index) {
        const size_t row = filtered ? p[index] : index;
        double total = 0.0;
        for (size_t d = 0; d < dim; ++d) {
            const double difference = static_cast<double>(data.horizontal[row * dim + d]) -
                                      static_cast<double>(q[d]);
            total += difference * difference;
        }
        all.push_back({std::sqrt(total), static_cast<int64_t>(row) - 5000});
    }
    std::sort(all.begin(), all.end(), Less{});
    Result result{};
    std::copy_n(all.begin(), std::min(k, count), result.begin());
    return result;
}

void equal(const Result &a, const Result &b) {
    for (size_t i = 0; i < k; ++i)
        if (a[i].pk != b[i].pk || std::memcmp(&a[i].distance, &b[i].distance, sizeof(double))) {
            std::cerr << "result mismatch at " << i << '\n'; std::abort();
        }
}


struct Stats{size_t exact=0,rejected=0,refined=0;bool encoded=false;};
__attribute__((noinline)) Result run(const Data&data,const Query&query,const std::vector<uint32_t>&postings,bool filtered,int variant,Stats*stats=nullptr){
 Heap heap;alignas(32)double prepared[dim];mvdb::exact_materialize_query_f64_avx2(query.data(),prepared,dim);
 Code qcode;double qr=0;bool quantized=variant>=1&&data.valid&&encode(query.data(),data.exponent,qcode,qr);
 if(stats)stats->encoded=quantized;
 const size_t count=filtered?postings.size():data.rows;unsigned misses=0,screen_misses=0;size_t revision=0;uint32_t limit=maximum;
 for(size_t pos=0;pos<count;++pos){
  const size_t before=pos;
  if(quantized&&heap.size==k){
   if(revision!=heap.revision){limit=cutoff(heap.values[0].distance,data.exponent,data.radius,qr);revision=heap.revision;}
   pos=advance(data.codes.data(),data.rows,qcode.data(),filtered?postings.data():nullptr,pos,count,limit);
  }else if(!quantized&&heap.cutoff_valid){
   pos=mvdb::compact_advance_coarse_128(data.horizontal.data(),data.rows,query.data(),filtered?postings.data():nullptr,pos,count,heap.cutoff,mvdb::ExactPreparedKind::Stack,misses,screen_misses);
  }
  if(stats)stats->rejected+=pos-before;
  if(pos==count)break;
  const size_t row=filtered?postings[pos]:pos;
  // Existing certified float32 cutoff: integer false positives are not
  // immediately sent through the more expensive ordered-double rerank.
  if(variant==2&&quantized&&heap.cutoff_valid){
   const float coarse=mvdb::ann_l2_sq_float32_avx2(data.horizontal.data()+row*dim,query.data(),dim);
   if(coarse>heap.cutoff&&coarse<=FLT_MAX){if(stats)++stats->refined;continue;}
  }
  double sum=mvdb::exact_l2_sq_authoritative(data.horizontal.data()+row*dim,query.data(),prepared,dim,true);
  if(stats)++stats->exact;
  heap.add(std::sqrt(sum),row);
 }
 return heap.finish();
}
uint32_t scalar_integer(const int8_t*x,const Code&q){uint32_t sum=0;for(size_t d=0;d<dim;++d){int v=int(x[d])-q[d];sum+=v*v;}return sum;}
double exact_distance(const float*x,const Query&q){double sum=0;for(size_t d=0;d<dim;++d){double v=double(x[d])-double(q[d]);sum+=v*v;}return std::sqrt(sum);}
void require(bool v,const char*what){if(!v){std::cerr<<"FAIL "<<what<<'\n';std::abort();}}
void correctness(){
 uint32_t bad_posting=0;
 require(advance(nullptr,0,nullptr,&bad_posting,0,1,0)==0,"invalid posting guarded before pointer");
 require(advance(nullptr,0,nullptr,nullptr,0,1,0)==0,"invalid unfiltered row guarded");
 require(cutoff(-1,0,0,0)==maximum,"negative cutoff fallback");
 require(cutoff(INFINITY,0,0,0)==maximum,"infinite cutoff fallback");

 std::mt19937 rng(61001);size_t comparisons=0,boundaries=0,rejected=0,encoded=0,refined_checks=0;
 for(size_t count:{0,1,9,10,15,16,17,31,32,33,127,128,129,257}){
  Data data(count);
  for(int pattern=0;pattern<7;++pattern){
   Query q{};for(float&v:q)v=(int(rng()%2001)-1000)/500.f;
   for(size_t row=0;row<count;++row)for(size_t d=0;d<dim;++d){
    float v=(int(rng()%2001)-1000)/500.f;
    if(pattern==1)v=q[d];if(pattern==2)v=d==0?float((count-row)/3):0;
    if(pattern==3)v=(row+d)%3==0?FLT_MAX:-FLT_MAX;
    if(pattern==4)v=(row+d)%2?FLT_MIN:-std::numeric_limits<float>::denorm_min();
    if(pattern==5)v=std::nextafter(q[d],(row+d)%2?INFINITY:-INFINITY);
    if(pattern==6)v=(row+d)%2?0.f:-0.f;
    data.horizontal[row*dim+d]=v;
   }
   data.prepare();require(data.valid,"finite data preparation");
   for(size_t stride:{1,2,10,100}){std::vector<uint32_t>p;for(size_t row=0;row<count;row+=stride)p.push_back(row);
    auto expected=oracle(data,q,p,stride!=1);for(int v=0;v<3;++v){equal(expected,run(data,q,p,stride!=1,v));++comparisons;}}
  }
 }
 for(size_t trial=0;trial<2000;++trial){
  Data data(16);Query q{};int common=int(rng()%277)-149;
  for(size_t d=0;d<dim;++d){
   auto sample=[&](){int e=trial%2?common:int(rng()%277)-149;return std::ldexp((int(rng()%2001)-1000)/1000.f,e);};
   q[d]=sample();for(size_t row=0;row<16;++row)data.horizontal[row*dim+d]=sample();
  }
  data.prepare();require(data.valid,"extreme finite preparation");Code qc;double qr;
  if(!encode(q.data(),data.exponent,qc,qr))continue;++encoded;
  for(size_t row=0;row<16;++row){
   const auto ix=data.codes.data()+row*dim;auto s=one_distance(ix,qc.data());require(s==scalar_integer(ix,qc),"integer SIMD equality");
   double exact=exact_distance(data.horizontal.data()+row*dim,q);
   for(double w:{std::nextafter(exact,0.0),exact,std::nextafter(exact,INFINITY),exact*.75,exact*.25,0.0}){
    ++boundaries;auto limit=cutoff(w,data.exponent,data.radius,qr);if(s>limit){++rejected;require(exact>w,"no false rejection");}
   }
  }
 }
 require(encoded>1000&&rejected>10000,"active finite rejection coverage");
 // All codes coincide but the actual float32 vectors differ. The second
 // filter must reject finite losers left ambiguous by the integer bound.
 Data close(16);Query same;same.fill(1.f);
 for(size_t row=0;row<16;++row)for(size_t d=0;d<dim;++d)close.horizontal[row*dim+d]=1.f+float(row+1)*0.000001f;
 close.prepare();Code cq;double cr;require(encode(same.data(),close.exponent,cq,cr),"close query encode");
 for(size_t row=0;row<16;++row){
  auto sum8=one_distance(close.codes.data()+row*dim,cq.data());require(sum8==0,"same code fixture");
  double exact=exact_distance(close.horizontal.data()+row*dim,same);
  for(double w:{0.0,exact*.25,exact*.75,exact,std::nextafter(exact,INFINITY)}){
   require(sum8<=cutoff(w,close.exponent,close.radius,cr),"integer ambiguity retained");
   double sq;float threshold;
   if(mvdb::exact_screen_cutoff(w,sq)&&mvdb::exact_float_screen_cutoff(sq,dim,threshold)){
    float coarse=mvdb::ann_l2_sq_float32_avx2(close.horizontal.data()+row*dim,same.data(),dim);
    if(coarse>threshold&&coarse<=FLT_MAX){require(exact>w,"refined no false rejection");++refined_checks;}
   }
  }
 }
 require(refined_checks>=32,"active refined finite rejection");

 // Exact maximal integer range and inaccessible page after128 code bytes.
 size_t page=static_cast<size_t>(sysconf(_SC_PAGESIZE));void*m=mmap(nullptr,page*2,PROT_READ|PROT_WRITE,MAP_PRIVATE|MAP_ANONYMOUS,-1,0);
 require(m!=MAP_FAILED&&mprotect(static_cast<char*>(m)+page,page,PROT_NONE)==0,"guard mapping");
 auto*x=reinterpret_cast<int8_t*>(static_cast<char*>(m)+page-dim);std::fill_n(x,dim,int8_t(-127));Code qc;qc.fill(127);
 require(one_distance(x,qc.data())==maximum,"max integer guarded load");munmap(m,page*2);
 Data fallback(1);fallback.horizontal.assign(dim,1.f);fallback.prepare();Query q;q.fill(1e30f);double radius;
 require(!encode(q.data(),fallback.exponent,qc,radius),"unencodable query fallback");
 q.fill(0.f);int saved=std::fegetround();std::fesetround(FE_UPWARD);require(!encode(q.data(),0,qc,radius),"rounding fallback");std::fesetround(saved);
 unsigned csr=_mm_getcsr();for(unsigned mask:{0x40U,0x8000U}){_mm_setcsr(csr|mask);require(!encode(q.data(),0,qc,radius),"MXCSR fallback");}_mm_setcsr(csr);
 std::cout<<"{\"type\":\"correctness\",\"full_sort_comparisons\":"<<comparisons<<",\"boundary_checks\":"<<boundaries<<",\"certified_rejections\":"<<rejected<<",\"encoded_trials\":"<<encoded<<",\"refined_boundary_rejections\":"<<refined_checks<<"}"<<std::endl;
}
} // namespace diagnostic
int main(){
 // The certified byte path requires AVX2; keep this corpus runnable when
 // AVX512 dispatch is deliberately disabled to validate its fallback.
 if(!mvdb::exact_byte_state_ok())return 77;
 diagnostic::correctness();
}
