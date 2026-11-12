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
#include "storage/fts/ob_fts_struct.h" // ObFTWordMap

namespace oceanbase
{
namespace storage
{

/**
 * Serialize the words of a fresh ObFTWordMap as one JSON string array binary.
 * The caller owns both the map and the allocator; no parser state or wrapper
 * object is retained. Word order is the map iteration order, exactly as in
 * ObFTParseHelper::make_token_array_json.
 */
int make_token_array_binary(const ObFTWordMap &words,
                            common::ObIAllocator &allocator,
                            common::ObString &binary);

} // namespace storage
} // namespace oceanbase
