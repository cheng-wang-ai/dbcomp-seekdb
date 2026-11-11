/*
 * Copyright (c) 2025 OceanBase.
 *
 * Licensed under the Apache License, Version 2.0 (the "License");
 * you may not use this file except in compliance with the License.
 * You may obtain a copy of the License at
 *
 *     http://www.apache.org/licenses/LICENSE-2.0
 *
 * Unless required by applicable law or agreed to in writing, software
 * distributed under the License is distributed on an "AS IS" BASIS,
 * WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
 * See the License for the specific language governing permissions and
 * limitations under the License.
 */

#pragma once
#include "lib/allocator/ob_allocator.h"
#include "lib/string/ob_string.h"
namespace oceanbase {
namespace common {
// Serialize default one-dimensional string arrays without constructing DOM nodes.
// The returned v0 document belongs to allocator; items may be null for count == 0.
int serialize_json_string_array(ObIAllocator *allocator, const ObString *items,
                                int64_t count, ObString &result);
} // namespace common
} // namespace oceanbase
