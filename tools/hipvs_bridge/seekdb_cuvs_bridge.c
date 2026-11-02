/* seekdb <-> hipVS bridge: plain-C CAGRA kNN; all cuVS/ROCm deps live here. */
#include "seekdb_cuvs_bridge.h"
#include <cuvs/core/c_api.h>
#include <cuvs/neighbors/cagra.h>
#include <dlpack/dlpack.h>
#ifdef __HIP_PLATFORM_AMD__
#include <cuvs/cuda_runtime.h>
#else
#include <cuda_runtime.h>
#endif
#include <stdint.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef struct {
  cuvsResources_t        res;
  cuvsCagraIndexParams_t ip;
  cuvsCagraIndex_t       idx;
  cuvsCagraSearchParams_t sp;
  size_t                 default_itopk_size;
  void*                  query_device;
  size_t                 query_capacity;
  _Float16*              query_host;
  size_t                 query_host_capacity;
  unsigned*              neighbors_device;
  size_t                 neighbors_capacity;
  float*                 distances_device;
  size_t                 distances_capacity;
  uint8_t                value_bits;
  long n, dim;
} sk_cuvs_index;

static const float SEEKDB_CUVS_HALF_MAX = 65504.0f;

static int seekdb_cuvs_mul_size(size_t lhs, size_t rhs, size_t* result)
{
  if (result == NULL || (lhs != 0 && rhs > SIZE_MAX / lhs)) return 1;
  *result = lhs * rhs;
  return 0;
}

static void seekdb_cuvs_free_workspace(sk_cuvs_index* h)
{
  if (h->distances_device) {
    cuvsRMMFree(h->res, h->distances_device, h->distances_capacity);
  }
  if (h->neighbors_device) {
    cuvsRMMFree(h->res, h->neighbors_device, h->neighbors_capacity);
  }
  if (h->query_device) {
    cuvsRMMFree(h->res, h->query_device, h->query_capacity);
  }
  free(h->query_host);
  h->distances_device = NULL; h->distances_capacity = 0;
  h->neighbors_device = NULL; h->neighbors_capacity = 0;
  h->query_device = NULL; h->query_capacity = 0;
  h->query_host = NULL; h->query_host_capacity = 0;
  if (h->sp) {
    cuvsCagraSearchParamsDestroy(h->sp);
    h->sp = NULL;
  }
}

static int seekdb_cuvs_reserve_workspace(sk_cuvs_index* h,
                                         size_t query_bytes,
                                         size_t result_bytes)
{
  int rc = 0;
  float* query_device = NULL;
  _Float16* query_host = NULL;
  unsigned* neighbors_device = NULL;
  float* distances_device = NULL;
  const int grow_query = query_bytes > h->query_capacity;
  const int grow_query_host = h->value_bits == 16 && query_bytes > h->query_host_capacity;
  const int grow_neighbors = result_bytes > h->neighbors_capacity;
  const int grow_distances = result_bytes > h->distances_capacity;

  if (grow_query &&
      cuvsRMMAlloc(h->res, (void**)&query_device, query_bytes) != CUVS_SUCCESS) { rc = 10; goto fail; }
  if (grow_query_host && (query_host = (_Float16*)malloc(query_bytes)) == NULL) { rc = 10; goto fail; }
  if (grow_neighbors &&
      cuvsRMMAlloc(h->res, (void**)&neighbors_device, result_bytes) != CUVS_SUCCESS) { rc = 11; goto fail; }
  if (grow_distances &&
      cuvsRMMAlloc(h->res, (void**)&distances_device, result_bytes) != CUVS_SUCCESS) { rc = 12; goto fail; }

  if (grow_query) {
    if (h->query_device) cuvsRMMFree(h->res, h->query_device, h->query_capacity);
    h->query_device = query_device; h->query_capacity = query_bytes;
  }
  if (grow_query_host) {
    free(h->query_host);
    h->query_host = query_host; h->query_host_capacity = query_bytes;
  }
  if (grow_neighbors) {
    if (h->neighbors_device) cuvsRMMFree(h->res, h->neighbors_device, h->neighbors_capacity);
    h->neighbors_device = neighbors_device; h->neighbors_capacity = result_bytes;
  }
  if (grow_distances) {
    if (h->distances_device) cuvsRMMFree(h->res, h->distances_device, h->distances_capacity);
    h->distances_device = distances_device; h->distances_capacity = result_bytes;
  }
  return 0;

fail:
  if (distances_device) cuvsRMMFree(h->res, distances_device, result_bytes);
  if (neighbors_device) cuvsRMMFree(h->res, neighbors_device, result_bytes);
  if (query_device) cuvsRMMFree(h->res, query_device, query_bytes);
  free(query_host);
  return rc;
}

static int seekdb_cuvs_read_index_metadata(sk_cuvs_index* h, long n, long dim)
{
  int rc = 1;
  DLManagedTensor dataset;
  memset(&dataset, 0, sizeof(dataset));
  if (cuvsCagraIndexGetDataset(h->idx, &dataset) == CUVS_SUCCESS &&
      dataset.dl_tensor.ndim == 2 && dataset.dl_tensor.shape != NULL &&
      dataset.dl_tensor.dtype.code == kDLFloat && dataset.dl_tensor.dtype.lanes == 1 &&
      (dataset.dl_tensor.dtype.bits == 16 || dataset.dl_tensor.dtype.bits == 32) &&
      dataset.dl_tensor.shape[0] == n && dataset.dl_tensor.shape[1] == dim) {
    h->value_bits = dataset.dl_tensor.dtype.bits;
    rc = 0;
  }
  if (dataset.deleter != NULL) dataset.deleter(&dataset);
  return rc;
}

void* seekdb_cuvs_build(const float* base, long n, long dim)
{
  size_t value_count = 0, dataset_bytes = 0;
  _Float16* base_half = NULL;
  int use_half = 1;
  sk_cuvs_index* h = (sk_cuvs_index*)calloc(1, sizeof(*h));
  if (!h || !base || n <= 0 || dim <= 0 ||
      seekdb_cuvs_mul_size((size_t)n, (size_t)dim, &value_count)) {
    free(h); return NULL;
  }
  for (size_t i = 0; i < value_count; ++i) {
    if (!isfinite(base[i])) {
      fprintf(stderr, "[seekdb_cuvs] non-finite dataset value\n");
      free(h); return NULL;
    }
    if (base[i] > SEEKDB_CUVS_HALF_MAX || base[i] < -SEEKDB_CUVS_HALF_MAX) use_half = 0;
  }
  if (use_half) {
    if (seekdb_cuvs_mul_size(value_count, sizeof(*base_half), &dataset_bytes) ||
        (base_half = (_Float16*)malloc(dataset_bytes)) == NULL) {
      free(h); return NULL;
    }
    for (size_t i = 0; i < value_count; ++i) base_half[i] = (_Float16)base[i];
  }
  if (cuvsResourcesCreate(&h->res) != CUVS_SUCCESS) { free(base_half); free(h); return NULL; }

  DLManagedTensor dset; long ds[2] = {n, dim};
  memset(&dset, 0, sizeof(dset));
  dset.dl_tensor.data = use_half ? (void*)base_half : (void*)base;
  dset.dl_tensor.device.device_type = kDLCPU; dset.dl_tensor.device.device_id = 0;
  dset.dl_tensor.ndim = 2;
  dset.dl_tensor.dtype.code = kDLFloat; dset.dl_tensor.dtype.bits = use_half ? 16 : 32;
  dset.dl_tensor.dtype.lanes = 1;
  dset.dl_tensor.shape = ds; dset.dl_tensor.strides = 0; dset.dl_tensor.byte_offset = 0;

  if (cuvsCagraIndexParamsCreate(&h->ip) != CUVS_SUCCESS) goto fail_res;
  h->ip->build_algo = NN_DESCENT;
  h->ip->graph_degree = 128;
  h->ip->intermediate_graph_degree = 256;
  h->ip->nn_descent_niter = 100;
  if (cuvsCagraIndexCreate(&h->idx)      != CUVS_SUCCESS) goto fail_ip;
  if (cuvsCagraBuild(h->res, h->ip, &dset, h->idx) != CUVS_SUCCESS) goto fail_idx;
  h->value_bits = use_half ? 16 : 32; h->n = n; h->dim = dim;
  free(base_half);
  return h;

fail_idx: cuvsCagraIndexDestroy(h->idx);
fail_ip:  cuvsCagraIndexParamsDestroy(h->ip);
fail_res: cuvsResourcesDestroy(h->res); free(base_half); free(h);
  fprintf(stderr, "[seekdb_cuvs] build failed: %s\n", cuvsGetLastErrorText());
  return NULL;
}

int seekdb_cuvs_search(void* handle, const float* query, long nq, long topk,
                       unsigned int* out_ids, float* out_dist)
{
  sk_cuvs_index* h = (sk_cuvs_index*)handle;
  if (!h || !query || !out_ids || nq <= 0 || topk <= 0 || h->dim <= 0) return 1;
  int rc = 0;
  const void* query_source = query;
  size_t query_count = 0, result_count = 0, query_bytes = 0, neighbors_bytes = 0, distances_bytes = 0;
  size_t required_itopk = 0;
  if (seekdb_cuvs_mul_size((size_t)nq, (size_t)h->dim, &query_count) ||
      (h->value_bits != 16 && h->value_bits != 32) ||
      seekdb_cuvs_mul_size(query_count, h->value_bits / 8, &query_bytes) ||
      seekdb_cuvs_mul_size((size_t)nq, (size_t)topk, &result_count) ||
      seekdb_cuvs_mul_size(result_count, sizeof(unsigned), &neighbors_bytes) ||
      seekdb_cuvs_mul_size(result_count, sizeof(float), &distances_bytes) ||
      neighbors_bytes != distances_bytes) { rc=9; goto done; }
  if (h->value_bits == 16) {
    for (size_t i = 0; i < query_count; ++i) {
      if (!isfinite(query[i]) || query[i] > SEEKDB_CUVS_HALF_MAX ||
          query[i] < -SEEKDB_CUVS_HALF_MAX) { rc=18; goto done; }
    }
  }
  if (seekdb_cuvs_mul_size((size_t)topk, 4, &required_itopk)) { rc=9; goto done; }
  if (required_itopk < 512) required_itopk = 512;
  if (!h->sp) {
    if (cuvsCagraSearchParamsCreate(&h->sp) != CUVS_SUCCESS) { rc=14; goto done; }
    h->default_itopk_size = h->sp->itopk_size;
  }
  if ((rc = seekdb_cuvs_reserve_workspace(h, query_bytes, neighbors_bytes)) != 0) goto done;
  if (h->value_bits == 16) {
    for (size_t i = 0; i < query_count; ++i) h->query_host[i] = (_Float16)query[i];
    query_source = h->query_host;
  }
  if (cudaMemcpy(h->query_device, query_source, query_bytes, cudaMemcpyDefault) != cudaSuccess) { rc=13; goto done; }
  {
    DLManagedTensor qt, nt, dt; long qs[2]={nq,h->dim}, nsh[2]={nq,topk}, dsh[2]={nq,topk};
    memset(&qt, 0, sizeof(qt));
    qt.dl_tensor.data=h->query_device; qt.dl_tensor.device.device_type=kDLCUDA; qt.dl_tensor.device.device_id=0;
    qt.dl_tensor.ndim=2; qt.dl_tensor.dtype.code=kDLFloat; qt.dl_tensor.dtype.bits=h->value_bits; qt.dl_tensor.dtype.lanes=1;
    qt.dl_tensor.shape=qs; qt.dl_tensor.strides=0; qt.dl_tensor.byte_offset=0;
    nt=qt; nt.dl_tensor.data=h->neighbors_device; nt.dl_tensor.dtype.code=kDLUInt;
    nt.dl_tensor.dtype.bits=32; nt.dl_tensor.shape=nsh;
    dt=qt; dt.dl_tensor.data=h->distances_device; dt.dl_tensor.dtype.code=kDLFloat;
    dt.dl_tensor.dtype.bits=32; dt.dl_tensor.shape=dsh;
    h->sp->itopk_size = h->default_itopk_size > required_itopk
                            ? h->default_itopk_size : required_itopk;
    h->sp->search_width = 4;
    cuvsFilter f; f.type=NO_FILTER; f.addr=(uintptr_t)0;
    if (cuvsCagraSearch(h->res, h->sp, h->idx, &qt, &nt, &dt, f) != CUVS_SUCCESS) { rc=15; goto done; }
    if (cudaMemcpy(out_ids, h->neighbors_device, neighbors_bytes, cudaMemcpyDefault) != cudaSuccess) { rc=16; goto done; }
    if (out_dist && cudaMemcpy(out_dist, h->distances_device, distances_bytes,
                              cudaMemcpyDefault) != cudaSuccess) { rc=17; goto done; }
  }
done:
  if (rc) fprintf(stderr, "[seekdb_cuvs] search rc=%d: %s\n", rc, cuvsGetLastErrorText());
  return rc;
}

static int seekdb_cuvs_candidate_less(float lhs_distance, unsigned lhs_offset,
                                      float rhs_distance, unsigned rhs_offset)
{
  if (lhs_distance < rhs_distance) return 1;
  if (rhs_distance < lhs_distance) return 0;
  return lhs_offset < rhs_offset;
}

int seekdb_cuvs_rerank_fp32(const float* base, long n, long dim,
                            const float* query, unsigned* candidate_offsets,
                            long candidate_count, long topk, float* out_dist)
{
  if (base == NULL || query == NULL || candidate_offsets == NULL || out_dist == NULL ||
      n <= 0 || dim <= 0 || topk <= 0 || candidate_count < topk || candidate_count > n) return 1;
  for (long i = 0; i < candidate_count; ++i) {
    const unsigned offset = candidate_offsets[i];
    if ((unsigned long)offset >= (unsigned long)n) return 2;
    for (long j = 0; j < i; ++j) {
      if (candidate_offsets[j] == offset) return 3;
    }
    float distance = 0.0f;
    const float* vector = base + (size_t)offset * (size_t)dim;
    for (long d = 0; d < dim; ++d) {
      const float delta = vector[d] - query[d];
      distance += delta * delta;
    }
    out_dist[i] = distance;
  }
  for (long i = 1; i < candidate_count; ++i) {
    const unsigned offset = candidate_offsets[i];
    const float distance = out_dist[i];
    long j = i;
    while (j > 0 && seekdb_cuvs_candidate_less(distance, offset,
                                                out_dist[j - 1], candidate_offsets[j - 1])) {
      candidate_offsets[j] = candidate_offsets[j - 1];
      out_dist[j] = out_dist[j - 1];
      --j;
    }
    candidate_offsets[j] = offset;
    out_dist[j] = distance;
  }
  return 0;
}

void seekdb_cuvs_free(void* handle)
{
  sk_cuvs_index* h = (sk_cuvs_index*)handle;
  if (!h) return;
  seekdb_cuvs_free_workspace(h);
  cuvsCagraIndexDestroy(h->idx);
  cuvsCagraIndexParamsDestroy(h->ip);
  cuvsResourcesDestroy(h->res);
  free(h);
}

int seekdb_cuvs_serialize(void* handle, const char* filename)
{
  sk_cuvs_index* index = (sk_cuvs_index*)handle;
  if (!index || !filename) return 1;
  if (cuvsCagraSerialize(index->res, filename, index->idx, true) != CUVS_SUCCESS) {
    fprintf(stderr, "[seekdb_cuvs] serialize failed: %s\n", cuvsGetLastErrorText());
    return 1;
  }
  return 0;
}

void* seekdb_cuvs_deserialize(const char* filename, long n, long dim)
{
  if (!filename || n <= 0 || dim <= 0) return NULL;
  sk_cuvs_index* index = (sk_cuvs_index*)calloc(1, sizeof(*index));
  if (!index) return NULL;
  if (cuvsResourcesCreate(&index->res) != CUVS_SUCCESS) goto fail;
  if (cuvsCagraIndexParamsCreate(&index->ip) != CUVS_SUCCESS) goto fail_res;
  if (cuvsCagraIndexCreate(&index->idx) != CUVS_SUCCESS) goto fail_ip;
  if (cuvsCagraDeserialize(index->res, filename, index->idx) != CUVS_SUCCESS) goto fail_idx;
  if (seekdb_cuvs_read_index_metadata(index, n, dim) != 0) {
    fprintf(stderr, "[seekdb_cuvs] snapshot dtype or shape mismatch, expected %ld x %ld\n", n, dim);
    goto fail_idx;
  }
  index->n = n;
  index->dim = dim;
  return index;
fail_idx:
  cuvsCagraIndexDestroy(index->idx);
fail_ip:
  cuvsCagraIndexParamsDestroy(index->ip);
fail_res:
  cuvsResourcesDestroy(index->res);
fail:
  fprintf(stderr, "[seekdb_cuvs] deserialize failed: %s\n", cuvsGetLastErrorText());
  free(index);
  return NULL;
}

int seekdb_cuvs_cagra_knn(const float* base, long n, long dim,
                          const float* query, long nq, long topk,
                          unsigned int* out_ids)
{
  if (base == NULL || query == NULL || out_ids == NULL ||
      n <= 0 || dim <= 0 || nq <= 0 || topk <= 0 || topk > n) return 1;
  const long candidate_count = n - topk < 16 ? n : topk + 16;
  size_t total = 0, ids_bytes = 0, distances_bytes = 0;
  if (seekdb_cuvs_mul_size((size_t)nq, (size_t)candidate_count, &total) ||
      seekdb_cuvs_mul_size(total, sizeof(unsigned), &ids_bytes) ||
      seekdb_cuvs_mul_size(total, sizeof(float), &distances_bytes)) return 1;
  unsigned* candidate_offsets = (unsigned*)malloc(ids_bytes);
  float* candidate_distances = (float*)malloc(distances_bytes);
  if (candidate_offsets == NULL || candidate_distances == NULL) {
    free(candidate_offsets); free(candidate_distances); return 1;
  }
  void* h = seekdb_cuvs_build(base, n, dim);
  if (!h) { free(candidate_offsets); free(candidate_distances); return 10; }
  int rc = seekdb_cuvs_search(h, query, nq, candidate_count,
                              candidate_offsets, candidate_distances);
  seekdb_cuvs_free(h);
  for (long q = 0; rc == 0 && q < nq; ++q) {
    const size_t candidate_base = (size_t)q * (size_t)candidate_count;
    rc = seekdb_cuvs_rerank_fp32(base, n, dim, query + (size_t)q * (size_t)dim,
                                 candidate_offsets + candidate_base, candidate_count, topk,
                                 candidate_distances + candidate_base);
    for (long i = 0; rc == 0 && i < topk; ++i) {
      out_ids[(size_t)q * (size_t)topk + (size_t)i] =
          candidate_offsets[candidate_base + (size_t)i];
    }
  }
  free(candidate_offsets);
  free(candidate_distances);
  return rc;
}
