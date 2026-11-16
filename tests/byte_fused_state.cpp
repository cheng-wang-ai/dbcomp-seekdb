// Actual Database lifecycle/budget test. Build with MVDB_STAGE1_TEST_COUNTERS.
#include "db.h"
#include <algorithm>
#include <array>
#include <cmath>
#include <cstring>
#include <filesystem>
#include <iomanip>
#include <iostream>
#include <map>
#include <sstream>
extern "C" {
extern uint64_t mvdb_byte_screen_queries;
extern uint64_t mvdb_byte_screen_rejections;
extern int mvdb_test_byte_alloc_fail;
extern int mvdb_test_byte_dot_alloc_fail;
extern uint64_t mvdb_byte_dot_queries;
}
extern "C" {
extern uint64_t mvdb_stage1_candidate_rows;
extern uint64_t mvdb_stage1_full_scan_rows;
extern uint64_t mvdb_byte_screen_rejections;
extern uint64_t mvdb_stage2_exact_simd_rows;
extern uint64_t mvdb_stage2_exact_certified_skips;
extern uint64_t mvdb_stage2_exact_scalar_rechecks;
extern uint64_t mvdb_stage2_exact_screen_backoff_rows;
extern uint64_t mvdb_stage2_exact_screen_recoveries;
extern uint64_t mvdb_stage2_exact_prepared_stack_rows;
extern uint64_t mvdb_stage2_exact_prepared_heap_rows;
extern uint64_t mvdb_stage2_exact_float_query_rows;

#ifdef MVDB_TEST_FUSED_CANDIDATE
extern uint64_t mvdb_fused_float_rejections;
extern uint64_t mvdb_fused_float_checked;
#endif
}
uint64_t load_counter(const uint64_t &v){return __atomic_load_n(&v,__ATOMIC_RELAXED);}
std::array<uint64_t,11> trace_counts(){return {load_counter(mvdb_stage1_candidate_rows),load_counter(mvdb_stage1_full_scan_rows),load_counter(mvdb_byte_screen_rejections),load_counter(mvdb_stage2_exact_simd_rows),load_counter(mvdb_stage2_exact_certified_skips),load_counter(mvdb_stage2_exact_scalar_rechecks),load_counter(mvdb_stage2_exact_screen_backoff_rows),load_counter(mvdb_stage2_exact_screen_recoveries),load_counter(mvdb_stage2_exact_prepared_stack_rows),load_counter(mvdb_stage2_exact_prepared_heap_rows),load_counter(mvdb_stage2_exact_float_query_rows)};}

namespace {
constexpr size_t D=128;
using Vec=std::array<float,D>;
struct Row{int cat,other;Vec v;};
using Model=std::map<int64_t,Row>;
size_t queries=0;
void check(bool yes,const char*why){if(!yes){std::cerr<<"FAIL "<<why<<'\n';std::abort();}}
std::string vec(const Vec&v){std::ostringstream s;s<<std::setprecision(9)<<'[';for(size_t d=0;d<D;++d){if(d)s<<',';s<<v[d];}s<<']';return s.str();}
void fill(mvdb::Database&db,const std::string&table,Model&m,float shift){
 db.execute("CREATE TABLE "+table+" (id BIGINT PRIMARY KEY, cat BIGINT, other BIGINT, v VECTOR(128));","exact");
 for(int start=0;start<4096;start+=100){std::string sql="INSERT INTO "+table+" VALUES ";for(int i=start;i<std::min(start+100,4096);++i){Row row;row.cat=i%2;row.other=i%3;for(size_t d=0;d<D;++d)row.v[d]=(int((i*73+d*37+(i*d)%101)%251)-125)/67.f+shift;m.emplace(i,row);if(i!=start)sql+=',';sql+='('+std::to_string(i)+','+std::to_string(row.cat)+','+std::to_string(row.other)+",'"+vec(row.v)+"')";}db.execute(sql+';',"exact");}
}
void query(mvdb::Database&db,const std::string&table,const Model&m,const Vec&q,size_t k=10,int filter=0){
 static const char*where[]={""," WHERE cat=0"," WHERE cat=1"," WHERE cat=1 AND other=1"," WHERE id<2048"};
 const auto before_counts=trace_counts();
 auto result=db.execute("SELECT id,L2_DISTANCE(v,'"+vec(q)+"') AS distance FROM "+table+where[filter]+" ORDER BY distance,id LIMIT "+std::to_string(k)+";","exact");
 std::vector<std::pair<double,int64_t>>want;
 for(const auto&[id,row]:m){if((filter==1&&row.cat!=0)||(filter==2&&row.cat!=1)||(filter==3&&(row.cat!=1||row.other!=1))||(filter==4&&id>=2048))continue;double sum=0;for(size_t d=0;d<D;++d){double x=double(row.v[d])-double(q[d]);sum+=x*x;}want.emplace_back(std::sqrt(sum),id);}
 std::sort(want.begin(),want.end());want.resize(std::min(k,want.size()));check(result.rows.size()==want.size(),"result count");
 for(size_t i=0;i<want.size();++i){check(result.rows[i][0].integer==want[i].second,"result PK/tie");check(result.rows[i][1].kind==mvdb::OutValue::Kind::Double,"double distance kind");check(std::memcmp(&result.rows[i][1].real,&want[i].first,sizeof(double))==0,"ordered double distance bits");}
 const auto after_counts=trace_counts();std::cout<<"{\"query\":"<<queries<<",\"counts\":[";
 for(size_t i=0;i<before_counts.size();++i){if(i)std::cout<<',';std::cout<<(after_counts[i]-before_counts[i]);}
 std::cout<<"],\"rows\":[";for(size_t i=0;i<result.rows.size();++i){if(i)std::cout<<',';uint64_t bits;std::memcpy(&bits,&result.rows[i][1].real,8);std::cout<<'['<<result.rows[i][0].integer<<','<<bits<<']';}std::cout<<"]}"<<std::endl;++queries;
}
void warm(mvdb::Database&db,const std::string&t,const Model&m,const Vec&q,bool codes,size_t k=10,int f=0){
 for(int i=0;i<64;++i){query(db,t,m,q,k,f);if(codes?db.test_byte_codes_valid():db.test_compact_valid())return;}check(false,"cache did not warm within bounded queries");
}
}
int main(int argc,char**argv){
 if(argc!=2)return 2;std::filesystem::create_directories(argv[1]);mvdb::Database db(argv[1]);db.open();Model uniform,late,ties;fill(db,"uniform",uniform,0);Vec q{};
 auto build=[&](const std::string&t,Model&m,bool all_ties){db.execute("CREATE TABLE "+t+"(id BIGINT PRIMARY KEY,cat BIGINT,other BIGINT,v VECTOR(128));","exact");for(int first=0;first<4096;first+=100){std::string sql="INSERT INTO "+t+" VALUES ";for(int id=first;id<std::min(first+100,4096);++id){Row row{id%2,id%3,{}};row.v.fill(all_ties||id<1024?0.f:2.f);m[id]=row;if(id!=first)sql+=',';sql+='('+std::to_string(id)+','+std::to_string(row.cat)+','+std::to_string(row.other)+",'"+vec(row.v)+"')";}db.execute(sql+';',"exact");}};
 build("late",late,false);build("ties",ties,true);
 for(const auto&name:{std::string("uniform"),std::string("late"),std::string("ties")}){
  const Model&m=name=="uniform"?uniform:(name=="late"?late:ties);warm(db,name,m,q,true);
  for(int i=0;i<12;++i){Vec query_vec{};if(i%3==1)for(size_t d=0;d<D;++d)query_vec[d]=float(int((i*97+d*23)%129)-64)/64.f;if(i%3==2)query_vec.fill(std::nextafter(0.f,1.f));query(db,name,m,query_vec,10,i%3);}
  query(db,name,m,q,1);query(db,name,m,q,64);query(db,name,m,q,65);query(db,name,m,q,10,3);
 }
 check(load_counter(mvdb_stage2_exact_screen_backoff_rows)>0,"backoff fixture active");check(load_counter(mvdb_stage2_exact_screen_recoveries)>0,"recovery fixture active");
 db.execute("UPDATE uniform SET v='"+vec(q)+"' WHERE id=1;","exact");uniform.at(1).v=q;warm(db,"uniform",uniform,q,true);query(db,"uniform",uniform,q,10,1);
 db.execute("BEGIN;","exact");query(db,"uniform",uniform,q);db.execute("ROLLBACK;","exact");warm(db,"uniform",uniform,q,true);
#ifdef MVDB_TEST_FUSED_CANDIDATE
 if(load_counter(mvdb_byte_dot_queries)>0){check(load_counter(mvdb_fused_float_rejections)>0&&load_counter(mvdb_fused_float_checked)>0,"actual fused rejection and checked-return active");}
 std::cerr<<"FUSED rejects="<<load_counter(mvdb_fused_float_rejections)<<" checked="<<load_counter(mvdb_fused_float_checked)<<'\n';
#endif
 db.close();mvdb::Database reopened(argv[1]);reopened.open();warm(reopened,"uniform",uniform,q,true);query(reopened,"late",late,q,10,1);reopened.close();std::cout<<"PASS fused state queries="<<queries<<'\n';
}
