#include "seekdb_cuvs_ivfpq_private.h"

#include <cuvs/core/c_api.h>
#include <cuvs/neighbors/cagra.h>
#include <cuvs/neighbors/cagra.hpp>

#include <cstdio>
#include <memory>

extern "C" int seekdb_cuvs_build_ivfpq_cpp(cuvsResources_t resources,
                                            cuvsCagraIndex_t output_index,
                                            const float* dataset_device,
                                            int64_t n,
                                            int64_t dim)
{
  if (resources == 0 || output_index == nullptr || dataset_device == nullptr ||
      n <= 0 || dim <= 0) {
    return 1;
  }

  auto* res = reinterpret_cast<raft::resources*>(resources);
  auto* out = output_index;
  if (out->addr != 0) return 1;

  try {
    namespace cagra = cuvs::neighbors::cagra;
    cagra::index_params params;
    params.metric = cuvs::distance::DistanceType::L2Expanded;
    params.graph_degree = 128;
    params.intermediate_graph_degree = 256;

    cagra::graph_build_params::ivf_pq_params ivf_params(
      raft::matrix_extent<int64_t>(n, dim), params.metric);
    // Reduce only the k-means training scratch; every dataset row is still indexed.
    ivf_params.build_params.kmeans_trainset_fraction = 0.5;
    ivf_params.search_params.n_probes = 8;
    ivf_params.search_params.max_internal_batch_size = 4096;
    ivf_params.search_params.coarse_search_dtype = CUDA_R_32F;
    ivf_params.search_params.lut_dtype = CUDA_R_32F;
    ivf_params.search_params.internal_distance_dtype = CUDA_R_32F;
    ivf_params.refinement_rate = 2.0f;
    params.graph_build_params = ivf_params;

    auto dataset = raft::make_device_matrix_view<const float, int64_t>(
      dataset_device, n, dim);
    auto index = std::make_unique<cagra::index<float, uint32_t>>(*res);
    *index = cagra::build(*res, params, dataset);

    out->dtype = DLDataType{kDLFloat, 32, 1};
    out->addr = reinterpret_cast<uintptr_t>(index.release());
    return 0;
  } catch (...) {
    std::fprintf(stderr, "[seekdb_cuvs] IVF-PQ build failed\n");
    return 1;
  }
}
