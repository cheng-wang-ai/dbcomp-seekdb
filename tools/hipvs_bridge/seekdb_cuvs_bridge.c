/* seekdb <-> hipVS bridge: plain-C CAGRA kNN; all cuVS/ROCm deps live here. */
#include "seekdb_cuvs_bridge.h"
#include <cuvs/core/c_api.h>
#include <cuvs/neighbors/cagra.h>
#include <dlpack/dlpack.h>
#ifdef __HIP_PLATFORM_AMD__
#include <cuvs/cuda_runtime.h>
#include <hip/hip_runtime_api.h>
#else
#include <cuda_runtime.h>
#endif
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>

typedef struct {
  cuvsResources_t        res;
  cuvsCagraIndexParams_t ip;
  cuvsIvfPqSearchParams_t ivf_sp;
  cuvsCagraIndex_t       idx;
  cuvsCagraSearchParams_t sp;
  size_t                 default_itopk_size;
  float*                 query_device;
  size_t                 query_capacity;
  unsigned*              neighbors_device;
  size_t                 neighbors_capacity;
  float*                 distances_device;
  size_t                 distances_capacity;
  float*                 dataset_device;
  size_t                 dataset_bytes;
  long n, dim;
} sk_cuvs_index;

static int seekdb_cuvs_mul_size(size_t lhs, size_t rhs, size_t* result)
{
  if (result == NULL || (lhs != 0 && rhs > SIZE_MAX / lhs)) return 1;
  *result = lhs * rhs;
  return 0;
}

static void seekdb_cuvs_clear_runtime_error(void)
{
#ifdef __HIP_PLATFORM_AMD__
  (void)hipGetLastError();
#else
  (void)cudaGetLastError();
#endif
}

static void seekdb_cuvs_free_ivf_params(sk_cuvs_index* h)
{
  if (h->ivf_sp) {
    if (h->ip && h->ip->graph_build_params) {
      h->ip->graph_build_params->ivf_pq_search_params = NULL;
    }
    cuvsIvfPqSearchParamsDestroy(h->ivf_sp);
    h->ivf_sp = NULL;
  }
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
  h->distances_device = NULL; h->distances_capacity = 0;
  h->neighbors_device = NULL; h->neighbors_capacity = 0;
  h->query_device = NULL; h->query_capacity = 0;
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
  unsigned* neighbors_device = NULL;
  float* distances_device = NULL;
  const int grow_query = query_bytes > h->query_capacity;
  const int grow_neighbors = result_bytes > h->neighbors_capacity;
  const int grow_distances = result_bytes > h->distances_capacity;

  if (grow_query &&
      cuvsRMMAlloc(h->res, (void**)&query_device, query_bytes) != CUVS_SUCCESS) { rc = 10; goto fail; }
  if (grow_neighbors &&
      cuvsRMMAlloc(h->res, (void**)&neighbors_device, result_bytes) != CUVS_SUCCESS) { rc = 11; goto fail; }
  if (grow_distances &&
      cuvsRMMAlloc(h->res, (void**)&distances_device, result_bytes) != CUVS_SUCCESS) { rc = 12; goto fail; }

  if (grow_query) {
    if (h->query_device) cuvsRMMFree(h->res, h->query_device, h->query_capacity);
    h->query_device = query_device; h->query_capacity = query_bytes;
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
  return rc;
}

void* seekdb_cuvs_build(const float* base, long n, long dim)
{
  size_t row_bytes = 0;
  size_t dataset_bytes = 0;
  if (!base || n <= 0 || dim <= 0 ||
      seekdb_cuvs_mul_size((size_t)dim, sizeof(float), &row_bytes) ||
      seekdb_cuvs_mul_size((size_t)n, row_bytes, &dataset_bytes)) {
    return NULL;
  }
  sk_cuvs_index* h = (sk_cuvs_index*)calloc(1, sizeof(*h));
  if (!h) return NULL;
  if (cuvsResourcesCreate(&h->res) != CUVS_SUCCESS) { free(h); return NULL; }

  DLManagedTensor dset; long ds[2] = {n, dim};
  dset.dl_tensor.data = (void*)base;
  dset.dl_tensor.device.device_type = kDLCPU; dset.dl_tensor.device.device_id = 0;
  dset.dl_tensor.ndim = 2;
  dset.dl_tensor.dtype.code = kDLFloat; dset.dl_tensor.dtype.bits = 32; dset.dl_tensor.dtype.lanes = 1;
  dset.dl_tensor.shape = ds; dset.dl_tensor.strides = 0; dset.dl_tensor.byte_offset = 0;

  if (cuvsCagraIndexParamsCreate(&h->ip) != CUVS_SUCCESS) goto fail_res;
  h->ip->build_algo = NN_DESCENT;
  h->ip->graph_degree = 128;
  h->ip->intermediate_graph_degree = 256;
  h->ip->nn_descent_niter = 60;
  if (cuvsCagraIndexCreate(&h->idx)      != CUVS_SUCCESS) goto fail_ip;
  if (row_bytes % 16 == 0) {
    float* dataset_device = NULL;
    if (cuvsRMMAlloc(h->res, (void**)&dataset_device, dataset_bytes) == CUVS_SUCCESS) {
      const int copy_rc = (int)cudaMemcpy(dataset_device, base, dataset_bytes, cudaMemcpyDefault);
      if (copy_rc == (int)cudaSuccess) {
        h->dataset_device = dataset_device;
        h->dataset_bytes = dataset_bytes;
        dset.dl_tensor.data = dataset_device;
        dset.dl_tensor.device.device_type = kDLCUDA;
        if (!h->ip->graph_build_params ||
            cuvsIvfPqSearchParamsCreate(&h->ivf_sp) != CUVS_SUCCESS) {
          goto fail_idx;
        }
        h->ivf_sp->n_probes = 8;
        h->ivf_sp->lut_dtype = CUDA_R_16F;
        h->ivf_sp->internal_distance_dtype = CUDA_R_16F;
        h->ivf_sp->preferred_shmem_carveout = 1.0;
        h->ip->graph_build_params->ivf_pq_build_params = NULL;
        h->ip->graph_build_params->ivf_pq_search_params = h->ivf_sp;
        h->ip->graph_build_params->refinement_rate = 2.0f;
        h->ip->build_algo = IVF_PQ;
      } else {
        const int free_rc = (int)cuvsRMMFree(h->res, dataset_device, dataset_bytes);
        seekdb_cuvs_clear_runtime_error();
        fprintf(stderr, "[seekdb_cuvs] dataset upload failed rc=%d, cleanup rc=%d\n",
                copy_rc, free_rc);
        goto fail_idx;
      }
    } else {
      seekdb_cuvs_clear_runtime_error();
    }
  }
  if (cuvsCagraBuild(h->res, h->ip, &dset, h->idx) != CUVS_SUCCESS) goto fail_idx;
  h->n = n; h->dim = dim;
  return h;

fail_idx: cuvsCagraIndexDestroy(h->idx);
  if (h->dataset_device) cuvsRMMFree(h->res, h->dataset_device, h->dataset_bytes);
  seekdb_cuvs_free_ivf_params(h);
fail_ip:  cuvsCagraIndexParamsDestroy(h->ip);
fail_res: cuvsResourcesDestroy(h->res); free(h);
  fprintf(stderr, "[seekdb_cuvs] build failed: %s\n", cuvsGetLastErrorText());
  return NULL;
}

int seekdb_cuvs_search(void* handle, const float* query, long nq, long topk,
                       unsigned int* out_ids, float* out_dist)
{
  sk_cuvs_index* h = (sk_cuvs_index*)handle;
  if (!h || !query || !out_ids || nq <= 0 || topk <= 0 || h->dim <= 0) return 1;
  int rc = 0;
  size_t query_count = 0, result_count = 0, query_bytes = 0, neighbors_bytes = 0, distances_bytes = 0;
  if (seekdb_cuvs_mul_size((size_t)nq, (size_t)h->dim, &query_count) ||
      seekdb_cuvs_mul_size(query_count, sizeof(float), &query_bytes) ||
      seekdb_cuvs_mul_size((size_t)nq, (size_t)topk, &result_count) ||
      seekdb_cuvs_mul_size(result_count, sizeof(unsigned), &neighbors_bytes) ||
      seekdb_cuvs_mul_size(result_count, sizeof(float), &distances_bytes) ||
      neighbors_bytes != distances_bytes) { rc=9; goto done; }
  size_t required_itopk = 0;
  if (seekdb_cuvs_mul_size((size_t)topk, 4, &required_itopk)) { rc=9; goto done; }
  if (required_itopk < 512) required_itopk = 512;
  if (!h->sp) {
    if (cuvsCagraSearchParamsCreate(&h->sp) != CUVS_SUCCESS) { rc=14; goto done; }
    h->default_itopk_size = h->sp->itopk_size;
  }
  if ((rc = seekdb_cuvs_reserve_workspace(h, query_bytes, neighbors_bytes)) != 0) goto done;
  if (cudaMemcpy(h->query_device, query, query_bytes, cudaMemcpyDefault) != cudaSuccess) { rc=13; goto done; }
  {
    DLManagedTensor qt, nt, dt; long qs[2]={nq,h->dim}, nsh[2]={nq,topk}, dsh[2]={nq,topk};
    qt.dl_tensor.data=h->query_device; qt.dl_tensor.device.device_type=kDLCUDA; qt.dl_tensor.device.device_id=0;
    qt.dl_tensor.ndim=2; qt.dl_tensor.dtype.code=kDLFloat; qt.dl_tensor.dtype.bits=32; qt.dl_tensor.dtype.lanes=1;
    qt.dl_tensor.shape=qs; qt.dl_tensor.strides=0; qt.dl_tensor.byte_offset=0;
    nt=qt; nt.dl_tensor.data=h->neighbors_device; nt.dl_tensor.dtype.code=kDLUInt; nt.dl_tensor.shape=nsh;
    dt=qt; dt.dl_tensor.data=h->distances_device; dt.dl_tensor.dtype.code=kDLFloat; dt.dl_tensor.shape=dsh;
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

void seekdb_cuvs_free(void* handle)
{
  sk_cuvs_index* h = (sk_cuvs_index*)handle;
  if (!h) return;
  seekdb_cuvs_free_workspace(h);
  cuvsCagraIndexDestroy(h->idx);
  if (h->dataset_device) {
    cuvsRMMFree(h->res, h->dataset_device, h->dataset_bytes);
  }
  seekdb_cuvs_free_ivf_params(h);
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
  {
    int64_t actual_n = 0;
    int64_t actual_dim = 0;
    if (cuvsCagraIndexGetSize(index->idx, &actual_n) != CUVS_SUCCESS ||
        cuvsCagraIndexGetDims(index->idx, &actual_dim) != CUVS_SUCCESS ||
        actual_n != n || actual_dim != dim) {
      fprintf(stderr, "[seekdb_cuvs] snapshot shape mismatch: %ld x %ld, expected %ld x %ld\n",
              (long)actual_n, (long)actual_dim, n, dim);
      goto fail_idx;
    }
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
  void* h = seekdb_cuvs_build(base, n, dim);
  if (!h) return 10;
  int rc = seekdb_cuvs_search(h, query, nq, topk, out_ids, NULL);
  seekdb_cuvs_free(h);
  return rc;
}
