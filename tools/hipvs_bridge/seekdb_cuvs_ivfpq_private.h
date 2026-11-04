#ifndef SEEKDB_CUVS_IVFPQ_PRIVATE_H
#define SEEKDB_CUVS_IVFPQ_PRIVATE_H

#include <cuvs/core/c_api.h>
#include <cuvs/neighbors/cagra.h>

#ifdef __cplusplus
extern "C" {
#endif

int seekdb_cuvs_build_ivfpq_cpp(cuvsResources_t resources,
                                cuvsCagraIndex_t output_index,
                                const float* dataset_device,
                                int64_t n, int64_t dim);

#ifdef __cplusplus
}
#endif

#endif
