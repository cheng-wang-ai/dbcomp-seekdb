#include "sql/engine/basic/ob_parquet_scan_utils.h"

#include <algorithm>
#include <cerrno>
#include <cmath>
#include <cstring>
#include <fcntl.h>
#include <iomanip>
#include <limits>
#include <sstream>
#include <sys/stat.h>
#include <unistd.h>

namespace oceanbase
{
namespace sql
{

namespace parquet_scan_detail
{

typedef CsvFileReader::Status Status;

enum CompactType
{
  CT_STOP = 0,
  CT_TRUE = 1,
  CT_FALSE = 2,
  CT_BYTE = 3,
  CT_I16 = 4,
  CT_I32 = 5,
  CT_I64 = 6,
  CT_DOUBLE = 7,
  CT_BINARY = 8,
  CT_LIST = 9,
  CT_SET = 10,
  CT_MAP = 11,
  CT_STRUCT = 12
};

enum PhysicalType
{
  PT_BOOLEAN = 0,
  PT_INT32 = 1,
  PT_INT64 = 2,
  PT_INT96 = 3,
  PT_FLOAT = 4,
  PT_DOUBLE = 5,
  PT_BYTE_ARRAY = 6,
  PT_FIXED_LEN_BYTE_ARRAY = 7
};

enum Encoding
{
  ENC_PLAIN = 0,
  ENC_PLAIN_DICTIONARY = 2,
  ENC_RLE = 3,
  ENC_BIT_PACKED = 4,
  ENC_RLE_DICTIONARY = 8
};

enum Annotation
{
  ANN_NONE,
  ANN_UTF8,
  ANN_DATE,
  ANN_TIMESTAMP_MILLIS,
  ANN_TIMESTAMP_MICROS,
  ANN_UNSUPPORTED
};

struct CompactReader
{
  CompactReader(const unsigned char *data, size_t size) : data_(data), size_(size), pos_(0) {}

  bool byte(unsigned char &value)
  {
    if (pos_ >= size_) return false;
    value = data_[pos_++];
    return true;
  }

  bool varint(uint64_t &value)
  {
    value = 0;
    for (int shift = 0; shift < 64; shift += 7) {
      unsigned char b = 0;
      if (!byte(b)) return false;
      if (shift == 63 && (b & 0xfeU) != 0) return false;
      value |= static_cast<uint64_t>(b & 0x7fU) << shift;
      if ((b & 0x80U) == 0) return true;
    }
    return false;
  }

  bool zigzag(int64_t &value)
  {
    uint64_t raw = 0;
    if (!varint(raw)) return false;
    value = static_cast<int64_t>((raw >> 1) ^ static_cast<uint64_t>(-static_cast<int64_t>(raw & 1U)));
    return true;
  }

  bool field(int16_t &last, int16_t &id, unsigned char &type)
  {
    unsigned char h = 0;
    if (!byte(h)) return false;
    type = h & 0x0fU;
    if (type == CT_STOP) {
      id = 0;
      return true;
    }
    const int delta = h >> 4;
    if (delta != 0) {
      id = static_cast<int16_t>(last + delta);
    } else {
      int64_t parsed = 0;
      if (!zigzag(parsed) || parsed < 0 || parsed > std::numeric_limits<int16_t>::max()) return false;
      id = static_cast<int16_t>(parsed);
    }
    last = id;
    return true;
  }

  bool integer(unsigned char type, int64_t &value)
  {
    return (type == CT_BYTE || type == CT_I16 || type == CT_I32 || type == CT_I64) && zigzag(value);
  }

  bool boolean(unsigned char type, bool &value)
  {
    if (type == CT_TRUE || type == CT_FALSE) {
      value = type == CT_TRUE;
      return true;
    }
    unsigned char b = 0;
    if (type != CT_BYTE || !byte(b)) return false;
    value = b != 0;
    return true;
  }

  bool binary(unsigned char type, std::string &value, size_t limit)
  {
    uint64_t length = 0;
    if (type != CT_BINARY || !varint(length) || length > limit || length > size_ - pos_) return false;
    value.assign(reinterpret_cast<const char *>(data_ + pos_), static_cast<size_t>(length));
    pos_ += static_cast<size_t>(length);
    return true;
  }

  bool list(unsigned char type, uint64_t &count, unsigned char &element_type)
  {
    if (type != CT_LIST && type != CT_SET) return false;
    unsigned char h = 0;
    if (!byte(h)) return false;
    count = h >> 4;
    element_type = h & 0x0fU;
    if (count == 15 && !varint(count)) return false;
    return true;
  }

  bool skip(unsigned char type, int depth = 0)
  {
    if (depth > 32) return false;
    if (type == CT_TRUE || type == CT_FALSE) return true;
    if (type == CT_BYTE) {
      unsigned char ignored = 0;
      return byte(ignored);
    }
    if (type == CT_I16 || type == CT_I32 || type == CT_I64) {
      uint64_t ignored = 0;
      return varint(ignored);
    }
    if (type == CT_DOUBLE) {
      if (size_ - pos_ < 8) return false;
      pos_ += 8;
      return true;
    }
    if (type == CT_BINARY) {
      uint64_t length = 0;
      if (!varint(length) || length > size_ - pos_) return false;
      pos_ += static_cast<size_t>(length);
      return true;
    }
    if (type == CT_LIST || type == CT_SET) {
      uint64_t count = 0;
      unsigned char element = 0;
      if (!list(type, count, element) || count > 100000000U) return false;
      for (uint64_t i = 0; i < count; ++i) if (!skip(element, depth + 1)) return false;
      return true;
    }
    if (type == CT_MAP) {
      uint64_t count = 0;
      if (!varint(count) || count > 100000000U) return false;
      if (count == 0) return true;
      unsigned char types = 0;
      if (!byte(types)) return false;
      for (uint64_t i = 0; i < count; ++i) {
        if (!skip(types >> 4, depth + 1) || !skip(types & 0x0fU, depth + 1)) return false;
      }
      return true;
    }
    if (type == CT_STRUCT) {
      int16_t last = 0;
      for (;;) {
        int16_t id = 0;
        unsigned char nested = 0;
        if (!field(last, id, nested)) return false;
        if (nested == CT_STOP) return true;
        if (!skip(nested, depth + 1)) return false;
      }
    }
    return false;
  }

  const unsigned char *data_;
  size_t size_;
  size_t pos_;
};

struct SchemaNode
{
  SchemaNode() : physical_(-1), repetition_(-1), children_(0), converted_(-1), annotation_(ANN_NONE) {}
  int physical_;
  int repetition_;
  int children_;
  int converted_;
  std::string name_;
  Annotation annotation_;
};

struct ColumnMeta
{
  ColumnMeta()
      : physical_(-1), codec_(-1), num_values_(0), total_compressed_(0), data_offset_(-1), dictionary_offset_(-1)
  {}
  int physical_;
  int codec_;
  int64_t num_values_;
  int64_t total_compressed_;
  int64_t data_offset_;
  int64_t dictionary_offset_;
  std::vector<std::string> path_;
};

struct RowGroupMeta
{
  RowGroupMeta() : num_rows_(0) {}
  int64_t num_rows_;
  std::vector<ColumnMeta> columns_;
};

struct FileMeta
{
  int64_t num_rows_;
  std::vector<SchemaNode> schema_;
  std::vector<RowGroupMeta> row_groups_;
};

struct PageHeader
{
  PageHeader()
      : type_(-1), uncompressed_(0), compressed_(0), num_values_(0), encoding_(-1), def_encoding_(-1),
        dict_values_(0), v2_num_rows_(0), v2_num_nulls_(0), rep_bytes_(0), def_bytes_(0), v2_compressed_(true)
  {}
  int type_;
  int32_t uncompressed_;
  int32_t compressed_;
  int32_t num_values_;
  int encoding_;
  int def_encoding_;
  int32_t dict_values_;
  int32_t v2_num_rows_;
  int32_t v2_num_nulls_;
  int32_t rep_bytes_;
  int32_t def_bytes_;
  bool v2_compressed_;
};

struct Cell
{
  Cell() : null_(true) {}
  bool null_;
  std::string value_;
};

static void set_error(std::string &error, const char *message)
{
  error.assign(message);
}

static FileFingerprint fingerprint_from_stat(const struct stat &st)
{
  FileFingerprint fp;
  fp.device_ = static_cast<uint64_t>(st.st_dev);
  fp.inode_ = static_cast<uint64_t>(st.st_ino);
  fp.size_ = static_cast<int64_t>(st.st_size);
#if defined(__APPLE__)
  fp.mtime_sec_ = st.st_mtimespec.tv_sec;
  fp.mtime_nsec_ = st.st_mtimespec.tv_nsec;
  fp.ctime_sec_ = st.st_ctimespec.tv_sec;
  fp.ctime_nsec_ = st.st_ctimespec.tv_nsec;
#else
  fp.mtime_sec_ = st.st_mtim.tv_sec;
  fp.mtime_nsec_ = st.st_mtim.tv_nsec;
  fp.ctime_sec_ = st.st_ctim.tv_sec;
  fp.ctime_nsec_ = st.st_ctim.tv_nsec;
#endif
  return fp;
}

static bool read_i32_le(const unsigned char *data, size_t size, size_t &pos, int32_t &value)
{
  if (size - pos < 4) return false;
  uint32_t v = static_cast<uint32_t>(data[pos]) |
               (static_cast<uint32_t>(data[pos + 1]) << 8) |
               (static_cast<uint32_t>(data[pos + 2]) << 16) |
               (static_cast<uint32_t>(data[pos + 3]) << 24);
  pos += 4;
  value = static_cast<int32_t>(v);
  return true;
}

static bool read_i64_le(const unsigned char *data, size_t size, size_t &pos, int64_t &value)
{
  if (size - pos < 8) return false;
  uint64_t v = 0;
  for (int i = 0; i < 8; ++i) v |= static_cast<uint64_t>(data[pos + i]) << (8 * i);
  pos += 8;
  value = static_cast<int64_t>(v);
  return true;
}

static bool read_varint(const unsigned char *data, size_t size, size_t &pos, uint64_t &value)
{
  value = 0;
  for (int shift = 0; shift < 64; shift += 7) {
    if (pos >= size) return false;
    const unsigned char b = data[pos++];
    if (shift == 63 && (b & 0xfeU) != 0) return false;
    value |= static_cast<uint64_t>(b & 0x7fU) << shift;
    if ((b & 0x80U) == 0) return true;
  }
  return false;
}

static bool parse_empty_struct(CompactReader &reader, unsigned char type)
{
  if (type != CT_STRUCT) return false;
  int16_t last = 0;
  for (;;) {
    int16_t id = 0;
    unsigned char nested = 0;
    if (!reader.field(last, id, nested)) return false;
    if (nested == CT_STOP) return true;
    if (!reader.skip(nested)) return false;
  }
}

static bool parse_time_unit(CompactReader &reader, unsigned char type, Annotation &annotation)
{
  if (type != CT_STRUCT) return false;
  int16_t last = 0;
  for (;;) {
    int16_t id = 0;
    unsigned char nested = 0;
    if (!reader.field(last, id, nested)) return false;
    if (nested == CT_STOP) return true;
    if ((id == 1 || id == 2 || id == 3) && nested == CT_STRUCT) {
      if (!parse_empty_struct(reader, nested)) return false;
      annotation = id == 1 ? ANN_TIMESTAMP_MILLIS : (id == 2 ? ANN_TIMESTAMP_MICROS : ANN_UNSUPPORTED);
    } else if (!reader.skip(nested)) {
      return false;
    }
  }
}

static bool parse_timestamp_type(CompactReader &reader, unsigned char type, Annotation &annotation)
{
  if (type != CT_STRUCT) return false;
  int16_t last = 0;
  for (;;) {
    int16_t id = 0;
    unsigned char nested = 0;
    if (!reader.field(last, id, nested)) return false;
    if (nested == CT_STOP) return true;
    if (id == 2) {
      if (!parse_time_unit(reader, nested, annotation)) return false;
    } else if (!reader.skip(nested)) {
      return false;
    }
  }
}

static bool parse_logical_type(CompactReader &reader, unsigned char type, Annotation &annotation)
{
  if (type != CT_STRUCT) return false;
  int16_t last = 0;
  for (;;) {
    int16_t id = 0;
    unsigned char nested = 0;
    if (!reader.field(last, id, nested)) return false;
    if (nested == CT_STOP) return true;
    if (id == 1 || id == 6) {
      if (!parse_empty_struct(reader, nested)) return false;
      annotation = id == 1 ? ANN_UTF8 : ANN_DATE;
    } else if (id == 8) {
      if (!parse_timestamp_type(reader, nested, annotation)) return false;
    } else {
      annotation = ANN_UNSUPPORTED;
      if (!reader.skip(nested)) return false;
    }
  }
}

static bool parse_schema_node(CompactReader &reader, SchemaNode &node, size_t string_limit)
{
  int16_t last = 0;
  for (;;) {
    int16_t id = 0;
    unsigned char type = 0;
    if (!reader.field(last, id, type)) return false;
    if (type == CT_STOP) break;
    int64_t value = 0;
    if (id == 1 && reader.integer(type, value)) node.physical_ = static_cast<int>(value);
    else if (id == 3 && reader.integer(type, value)) node.repetition_ = static_cast<int>(value);
    else if (id == 4 && reader.binary(type, node.name_, string_limit)) {}
    else if (id == 5 && reader.integer(type, value)) node.children_ = static_cast<int>(value);
    else if (id == 6 && reader.integer(type, value)) node.converted_ = static_cast<int>(value);
    else if (id == 10) {
      if (!parse_logical_type(reader, type, node.annotation_)) return false;
    } else if (!reader.skip(type)) return false;
  }
  if (node.annotation_ == ANN_NONE) {
    if (node.converted_ == 0) node.annotation_ = ANN_UTF8;
    else if (node.converted_ == 6) node.annotation_ = ANN_DATE;
    else if (node.converted_ == 9) node.annotation_ = ANN_TIMESTAMP_MILLIS;
    else if (node.converted_ == 10) node.annotation_ = ANN_TIMESTAMP_MICROS;
    else if (node.converted_ >= 0) node.annotation_ = ANN_UNSUPPORTED;
  }
  return !node.name_.empty();
}

static bool parse_column_meta(CompactReader &reader, unsigned char outer_type, ColumnMeta &column, size_t string_limit)
{
  if (outer_type != CT_STRUCT) return false;
  int16_t last = 0;
  for (;;) {
    int16_t id = 0;
    unsigned char type = 0;
    if (!reader.field(last, id, type)) return false;
    if (type == CT_STOP) break;
    int64_t value = 0;
    if (id == 1 && reader.integer(type, value)) column.physical_ = static_cast<int>(value);
    else if (id == 3) {
      uint64_t count = 0;
      unsigned char element = 0;
      if (!reader.list(type, count, element) || count > 1024 || element != CT_BINARY) return false;
      for (uint64_t i = 0; i < count; ++i) {
        std::string part;
        if (!reader.binary(element, part, string_limit)) return false;
        column.path_.push_back(part);
      }
    } else if (id == 4 && reader.integer(type, value)) column.codec_ = static_cast<int>(value);
    else if (id == 5 && reader.integer(type, value)) column.num_values_ = value;
    else if (id == 7 && reader.integer(type, value)) column.total_compressed_ = value;
    else if (id == 9 && reader.integer(type, value)) column.data_offset_ = value;
    else if (id == 11 && reader.integer(type, value)) column.dictionary_offset_ = value;
    else if (!reader.skip(type)) return false;
  }
  return column.physical_ >= 0 && column.codec_ >= 0 && column.num_values_ >= 0 &&
         column.total_compressed_ >= 0 && column.data_offset_ >= 0 && !column.path_.empty();
}

static bool parse_column_chunk(CompactReader &reader, unsigned char type, ColumnMeta &column, size_t string_limit)
{
  if (type != CT_STRUCT) return false;
  int16_t last = 0;
  bool found = false;
  for (;;) {
    int16_t id = 0;
    unsigned char nested = 0;
    if (!reader.field(last, id, nested)) return false;
    if (nested == CT_STOP) break;
    if (id == 1) {
      std::string external_path;
      if (!reader.binary(nested, external_path, string_limit) || !external_path.empty()) return false;
    } else if (id == 3) {
      if (!parse_column_meta(reader, nested, column, string_limit)) return false;
      found = true;
    } else if (!reader.skip(nested)) return false;
  }
  return found;
}

static bool parse_row_group(CompactReader &reader, RowGroupMeta &row_group, int64_t max_columns, size_t string_limit)
{
  int16_t last = 0;
  for (;;) {
    int16_t id = 0;
    unsigned char type = 0;
    if (!reader.field(last, id, type)) return false;
    if (type == CT_STOP) break;
    int64_t value = 0;
    if (id == 1) {
      uint64_t count = 0;
      unsigned char element = 0;
      if (!reader.list(type, count, element) || element != CT_STRUCT || count > static_cast<uint64_t>(max_columns)) return false;
      row_group.columns_.resize(static_cast<size_t>(count));
      for (size_t i = 0; i < row_group.columns_.size(); ++i) {
        if (!parse_column_chunk(reader, element, row_group.columns_[i], string_limit)) return false;
      }
    } else if (id == 3 && reader.integer(type, value)) row_group.num_rows_ = value;
    else if (!reader.skip(type)) return false;
  }
  return row_group.num_rows_ >= 0 && !row_group.columns_.empty();
}

static bool parse_file_meta(const unsigned char *data,
                            size_t size,
                            const ParquetFileOptions &options,
                            FileMeta &meta)
{
  CompactReader reader(data, size);
  int16_t last = 0;
  meta.num_rows_ = 0;
  bool have_schema = false;
  bool have_groups = false;
  for (;;) {
    int16_t id = 0;
    unsigned char type = 0;
    if (!reader.field(last, id, type)) return false;
    if (type == CT_STOP) break;
    int64_t value = 0;
    if (id == 2) {
      uint64_t count = 0;
      unsigned char element = 0;
      if (!reader.list(type, count, element) || element != CT_STRUCT || count == 0 ||
          count > static_cast<uint64_t>(options.max_columns_ + 1)) return false;
      meta.schema_.resize(static_cast<size_t>(count));
      for (size_t i = 0; i < meta.schema_.size(); ++i) {
        if (!parse_schema_node(reader, meta.schema_[i], static_cast<size_t>(options.max_value_bytes_))) return false;
      }
      have_schema = true;
    } else if (id == 3 && reader.integer(type, value)) meta.num_rows_ = value;
    else if (id == 4) {
      uint64_t count = 0;
      unsigned char element = 0;
      if (!reader.list(type, count, element) || element != CT_STRUCT || count > 1000000U) return false;
      meta.row_groups_.resize(static_cast<size_t>(count));
      for (size_t i = 0; i < meta.row_groups_.size(); ++i) {
        if (!parse_row_group(reader, meta.row_groups_[i], options.max_columns_,
                             static_cast<size_t>(options.max_value_bytes_))) return false;
      }
      have_groups = true;
    } else if (!reader.skip(type)) return false;
  }
  return reader.pos_ == size && have_schema && have_groups && meta.num_rows_ >= 0;
}

static bool parse_data_page_header(CompactReader &reader, unsigned char type, PageHeader &page)
{
  if (type != CT_STRUCT) return false;
  int16_t last = 0;
  for (;;) {
    int16_t id = 0;
    unsigned char nested = 0;
    if (!reader.field(last, id, nested)) return false;
    if (nested == CT_STOP) return true;
    int64_t value = 0;
    if (id == 1 && reader.integer(nested, value)) page.num_values_ = static_cast<int32_t>(value);
    else if (id == 2 && reader.integer(nested, value)) page.encoding_ = static_cast<int>(value);
    else if (id == 3 && reader.integer(nested, value)) page.def_encoding_ = static_cast<int>(value);
    else if (!reader.skip(nested)) return false;
  }
}

static bool parse_dictionary_page_header(CompactReader &reader, unsigned char type, PageHeader &page)
{
  if (type != CT_STRUCT) return false;
  int16_t last = 0;
  for (;;) {
    int16_t id = 0;
    unsigned char nested = 0;
    if (!reader.field(last, id, nested)) return false;
    if (nested == CT_STOP) return true;
    int64_t value = 0;
    if (id == 1 && reader.integer(nested, value)) page.dict_values_ = static_cast<int32_t>(value);
    else if (id == 2 && reader.integer(nested, value)) page.encoding_ = static_cast<int>(value);
    else if (!reader.skip(nested)) return false;
  }
}

static bool parse_data_page_header_v2(CompactReader &reader, unsigned char type, PageHeader &page)
{
  if (type != CT_STRUCT) return false;
  int16_t last = 0;
  for (;;) {
    int16_t id = 0;
    unsigned char nested = 0;
    if (!reader.field(last, id, nested)) return false;
    if (nested == CT_STOP) return true;
    int64_t value = 0;
    bool flag = false;
    if (id == 1 && reader.integer(nested, value)) page.num_values_ = static_cast<int32_t>(value);
    else if (id == 2 && reader.integer(nested, value)) page.v2_num_nulls_ = static_cast<int32_t>(value);
    else if (id == 3 && reader.integer(nested, value)) page.v2_num_rows_ = static_cast<int32_t>(value);
    else if (id == 4 && reader.integer(nested, value)) page.encoding_ = static_cast<int>(value);
    else if (id == 5 && reader.integer(nested, value)) page.def_bytes_ = static_cast<int32_t>(value);
    else if (id == 6 && reader.integer(nested, value)) page.rep_bytes_ = static_cast<int32_t>(value);
    else if (id == 7 && reader.boolean(nested, flag)) page.v2_compressed_ = flag;
    else if (!reader.skip(nested)) return false;
  }
}

static bool parse_page_header(const unsigned char *data, size_t size, PageHeader &page, size_t &consumed)
{
  CompactReader reader(data, size);
  int16_t last = 0;
  bool have_type = false;
  bool have_uncompressed_size = false;
  bool have_compressed_size = false;
  for (;;) {
    int16_t id = 0;
    unsigned char type = 0;
    if (!reader.field(last, id, type)) return false;
    if (type == CT_STOP) break;
    int64_t value = 0;
    if (id == 1 && reader.integer(type, value)) { page.type_ = static_cast<int>(value); have_type = true; }
    else if (id == 2 && reader.integer(type, value)) { page.uncompressed_ = static_cast<int32_t>(value); have_uncompressed_size = true; }
    else if (id == 3 && reader.integer(type, value)) { page.compressed_ = static_cast<int32_t>(value); have_compressed_size = true; }
    else if (id == 5) { if (!parse_data_page_header(reader, type, page)) return false; }
    else if (id == 7) { if (!parse_dictionary_page_header(reader, type, page)) return false; }
    else if (id == 8) { if (!parse_data_page_header_v2(reader, type, page)) return false; }
    else if (!reader.skip(type)) return false;
  }
  consumed = reader.pos_;
  return have_type && have_uncompressed_size && have_compressed_size && page.uncompressed_ >= 0 && page.compressed_ >= 0;
}

static bool snappy_decompress(const unsigned char *data,
                              size_t size,
                              size_t expected_size,
                              std::vector<unsigned char> &output)
{
  size_t pos = 0;
  uint64_t declared = 0;
  if (!read_varint(data, size, pos, declared) || declared != expected_size) return false;
  output.clear();
  output.reserve(expected_size);
  while (pos < size && output.size() < expected_size) {
    const unsigned char tag = data[pos++];
    const unsigned char kind = tag & 3U;
    if (kind == 0) {
      uint64_t length = tag >> 2;
      if (length < 60) {
        ++length;
      } else {
        const size_t count = static_cast<size_t>(length - 59);
        if (count > 4 || size - pos < count) return false;
        length = 0;
        for (size_t i = 0; i < count; ++i) length |= static_cast<uint64_t>(data[pos++]) << (8 * i);
        ++length;
      }
      if (length > size - pos || length > expected_size - output.size()) return false;
      output.insert(output.end(), data + pos, data + pos + static_cast<size_t>(length));
      pos += static_cast<size_t>(length);
    } else {
      size_t length = 0;
      uint32_t offset = 0;
      if (kind == 1) {
        if (pos >= size) return false;
        length = 4U + ((tag >> 2) & 7U);
        offset = (static_cast<uint32_t>(tag & 0xe0U) << 3) | data[pos++];
      } else if (kind == 2) {
        if (size - pos < 2) return false;
        length = 1U + (tag >> 2);
        offset = static_cast<uint32_t>(data[pos]) | (static_cast<uint32_t>(data[pos + 1]) << 8);
        pos += 2;
      } else {
        if (size - pos < 4) return false;
        length = 1U + (tag >> 2);
        offset = static_cast<uint32_t>(data[pos]) | (static_cast<uint32_t>(data[pos + 1]) << 8) |
                 (static_cast<uint32_t>(data[pos + 2]) << 16) | (static_cast<uint32_t>(data[pos + 3]) << 24);
        pos += 4;
      }
      if (offset == 0 || offset > output.size() || length > expected_size - output.size()) return false;
      for (size_t i = 0; i < length; ++i) output.push_back(output[output.size() - offset]);
    }
  }
  return pos == size && output.size() == expected_size;
}

static bool decode_hybrid(const unsigned char *data,
                          size_t size,
                          int bit_width,
                          size_t wanted,
                          std::vector<uint32_t> &values,
                          size_t &consumed)
{
  if (bit_width < 0 || bit_width > 32) return false;
  size_t pos = 0;
  values.clear();
  values.reserve(wanted);
  while (values.size() < wanted) {
    uint64_t header = 0;
    if (!read_varint(data, size, pos, header) || header == 0) return false;
    if ((header & 1U) == 0) {
      const uint64_t count = header >> 1;
      const size_t byte_width = static_cast<size_t>((bit_width + 7) / 8);
      if (count == 0 || size - pos < byte_width) return false;
      uint32_t value = 0;
      for (size_t i = 0; i < byte_width; ++i) value |= static_cast<uint32_t>(data[pos++]) << (8 * i);
      const size_t emit = std::min(static_cast<size_t>(count), wanted - values.size());
      values.insert(values.end(), emit, value);
    } else {
      const uint64_t groups = header >> 1;
      if (groups == 0 || groups > std::numeric_limits<size_t>::max() / 8) return false;
      const size_t count = static_cast<size_t>(groups) * 8;
      const uint64_t bits = static_cast<uint64_t>(count) * static_cast<unsigned>(bit_width);
      const size_t bytes = static_cast<size_t>((bits + 7) / 8);
      if (size - pos < bytes) return false;
      uint64_t bit_pos = 0;
      const size_t emit = std::min(count, wanted - values.size());
      for (size_t i = 0; i < emit; ++i) {
        uint32_t value = 0;
        for (int bit = 0; bit < bit_width; ++bit) {
          const uint64_t absolute = bit_pos + static_cast<unsigned>(bit);
          value |= static_cast<uint32_t>((data[pos + absolute / 8] >> (absolute % 8)) & 1U) << bit;
        }
        values.push_back(value);
        bit_pos += static_cast<unsigned>(bit_width);
      }
      pos += bytes;
    }
  }
  consumed = pos;
  return true;
}

static bool valid_utf8(const std::string &value)
{
  const unsigned char *p = reinterpret_cast<const unsigned char *>(value.data());
  size_t i = 0;
  while (i < value.size()) {
    const unsigned char c = p[i++];
    if (c < 0x80) continue;
    int continuation = 0;
    uint32_t code = 0;
    if ((c & 0xe0U) == 0xc0U) { continuation = 1; code = c & 0x1fU; if (code < 2) return false; }
    else if ((c & 0xf0U) == 0xe0U) { continuation = 2; code = c & 0x0fU; }
    else if ((c & 0xf8U) == 0xf0U) { continuation = 3; code = c & 0x07U; if (code > 4) return false; }
    else return false;
    if (value.size() - i < static_cast<size_t>(continuation)) return false;
    for (int j = 0; j < continuation; ++j) {
      const unsigned char d = p[i++];
      if ((d & 0xc0U) != 0x80U) return false;
      code = (code << 6) | (d & 0x3fU);
    }
    if ((continuation == 2 && code < 0x800U) || (continuation == 3 && code < 0x10000U) ||
        (code >= 0xd800U && code <= 0xdfffU) || code > 0x10ffffU) return false;
  }
  return true;
}

static void civil_from_days(int64_t z, int &year, unsigned &month, unsigned &day)
{
  z += 719468;
  const int64_t era = (z >= 0 ? z : z - 146096) / 146097;
  const unsigned doe = static_cast<unsigned>(z - era * 146097);
  const unsigned yoe = (doe - doe / 1460 + doe / 36524 - doe / 146096) / 365;
  year = static_cast<int>(yoe) + static_cast<int>(era * 400);
  const unsigned doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
  const unsigned mp = (5 * doy + 2) / 153;
  day = doy - (153 * mp + 2) / 5 + 1;
  month = mp + (mp < 10 ? 3 : static_cast<unsigned>(-9));
  year += month <= 2;
}

static std::string format_date(int64_t days)
{
  int year = 0;
  unsigned month = 0;
  unsigned day = 0;
  civil_from_days(days, year, month, day);
  std::ostringstream out;
  out << std::setfill('0') << std::setw(4) << year << '-' << std::setw(2) << month << '-' << std::setw(2) << day;
  return out.str();
}

static std::string format_timestamp(int64_t value, int64_t units_per_second)
{
  int64_t seconds = value / units_per_second;
  int64_t fraction = value % units_per_second;
  if (fraction < 0) { fraction += units_per_second; --seconds; }
  int64_t days = seconds / 86400;
  int64_t second_of_day = seconds % 86400;
  if (second_of_day < 0) { second_of_day += 86400; --days; }
  int year = 0;
  unsigned month = 0;
  unsigned day = 0;
  civil_from_days(days, year, month, day);
  std::ostringstream out;
  out << std::setfill('0') << std::setw(4) << year << '-' << std::setw(2) << month << '-' << std::setw(2) << day
      << ' ' << std::setw(2) << (second_of_day / 3600) << ':' << std::setw(2) << ((second_of_day / 60) % 60)
      << ':' << std::setw(2) << (second_of_day % 60);
  if (fraction != 0) {
    const int width = units_per_second == 1000 ? 3 : 6;
    out << '.' << std::setw(width) << fraction;
  }
  return out.str();
}

static bool schema_type(const SchemaNode &node, FileColumnType &type)
{
  if (node.annotation_ == ANN_UNSUPPORTED) return false;
  if (node.physical_ == PT_BOOLEAN && node.annotation_ == ANN_NONE) type = FILE_COLUMN_BOOLEAN;
  else if (node.physical_ == PT_INT32 && node.annotation_ == ANN_DATE) type = FILE_COLUMN_DATE;
  else if ((node.physical_ == PT_INT32 || node.physical_ == PT_INT64) && node.annotation_ == ANN_NONE) type = FILE_COLUMN_BIGINT;
  else if (node.physical_ == PT_INT64 &&
           (node.annotation_ == ANN_TIMESTAMP_MILLIS || node.annotation_ == ANN_TIMESTAMP_MICROS)) type = FILE_COLUMN_DATETIME;
  else if ((node.physical_ == PT_FLOAT || node.physical_ == PT_DOUBLE) && node.annotation_ == ANN_NONE) type = FILE_COLUMN_DOUBLE;
  else if (node.physical_ == PT_BYTE_ARRAY && (node.annotation_ == ANN_NONE || node.annotation_ == ANN_UTF8)) type = FILE_COLUMN_VARCHAR;
  else return false;
  return true;
}

static int bit_width_for(uint32_t value)
{
  int width = 0;
  while (value != 0) { ++width; value >>= 1; }
  return width;
}

} // namespace parquet_scan_detail

using namespace parquet_scan_detail;

struct ParquetFileReader::Impl
{
  Impl()
      : fd_(-1), row_group_index_(0), row_index_(0), record_number_(0), open_(false)
  {}

  Status check_unchanged(std::string &error) const
  {
    struct stat st;
    if (fd_ < 0 || fstat(fd_, &st) != 0) {
      error = std::string("cannot stat parquet file: ") + std::strerror(errno);
      return CsvFileReader::IO_ERROR;
    }
    if (!S_ISREG(st.st_mode)) {
      set_error(error, "parquet input is not a regular file");
      return CsvFileReader::IO_ERROR;
    }
    if (fingerprint_from_stat(st) != fingerprint_) {
      set_error(error, "parquet file changed during scan");
      return CsvFileReader::FILE_CHANGED;
    }
    return CsvFileReader::OK;
  }

  Status pread_exact(int64_t offset, unsigned char *data, size_t size, std::string &error) const
  {
    Status status = check_unchanged(error);
    if (status != CsvFileReader::OK) return status;
    if (offset < 0 || offset > fingerprint_.size_ || size > static_cast<uint64_t>(fingerprint_.size_ - offset)) {
      set_error(error, "parquet read lies outside the file");
      return CsvFileReader::BAD_RECORD;
    }
    size_t done = 0;
    while (done < size) {
      const ssize_t n = pread(fd_, data + done, size - done, static_cast<off_t>(offset + done));
      if (n < 0) {
        if (errno == EINTR) continue;
        error = std::string("cannot read parquet file: ") + std::strerror(errno);
        return CsvFileReader::IO_ERROR;
      }
      if (n == 0) {
        set_error(error, "unexpected end of parquet file");
        return CsvFileReader::BAD_RECORD;
      }
      done += static_cast<size_t>(n);
    }
    return check_unchanged(error);
  }

  Status parse_footer(std::string &error)
  {
    if (fingerprint_.size_ < 12) {
      set_error(error, "parquet file is too short");
      return CsvFileReader::BAD_RECORD;
    }
    unsigned char trailer[8];
    Status status = pread_exact(fingerprint_.size_ - 8, trailer, sizeof(trailer), error);
    if (status != CsvFileReader::OK) return status;
    if (std::memcmp(trailer + 4, "PAR1", 4) != 0) {
      set_error(error, "invalid parquet trailer magic");
      return CsvFileReader::BAD_RECORD;
    }
    const uint32_t footer_size = static_cast<uint32_t>(trailer[0]) |
                                 (static_cast<uint32_t>(trailer[1]) << 8) |
                                 (static_cast<uint32_t>(trailer[2]) << 16) |
                                 (static_cast<uint32_t>(trailer[3]) << 24);
    if (footer_size == 0 || footer_size > static_cast<uint64_t>(options_.max_footer_bytes_) ||
        footer_size > static_cast<uint64_t>(fingerprint_.size_ - 12)) {
      set_error(error, "parquet footer exceeds its configured limit or file bounds");
      return CsvFileReader::LIMIT_EXCEEDED;
    }
    unsigned char magic[4];
    status = pread_exact(0, magic, sizeof(magic), error);
    if (status != CsvFileReader::OK) return status;
    if (std::memcmp(magic, "PAR1", 4) != 0) {
      set_error(error, "invalid parquet header magic");
      return CsvFileReader::BAD_RECORD;
    }
    std::vector<unsigned char> footer(footer_size);
    status = pread_exact(fingerprint_.size_ - 8 - footer_size, footer.data(), footer.size(), error);
    if (status != CsvFileReader::OK) return status;
    meta_ = FileMeta();
    if (!parse_file_meta(footer.data(), footer.size(), options_, meta_)) {
      set_error(error, "invalid or unsupported parquet footer metadata");
      return CsvFileReader::BAD_RECORD;
    }
    if (meta_.schema_.size() < 2 || meta_.schema_[0].children_ != static_cast<int>(meta_.schema_.size() - 1) ||
        meta_.schema_[0].physical_ >= 0) {
      set_error(error, "nested parquet schemas are not supported");
      return CsvFileReader::BAD_RECORD;
    }
    file_schema_.clear();
    int64_t row_count = 0;
    for (size_t i = 1; i < meta_.schema_.size(); ++i) {
      const SchemaNode &node = meta_.schema_[i];
      if (node.children_ != 0 || (node.repetition_ != 0 && node.repetition_ != 1)) {
        set_error(error, "nested or repeated parquet columns are not supported");
        return CsvFileReader::BAD_RECORD;
      }
      FileColumnSchema column;
      if (!schema_type(node, column.type_)) {
        set_error(error, "parquet column uses an unsupported physical or logical type");
        return CsvFileReader::BAD_RECORD;
      }
      column.name_ = node.name_;
      column.nullable_ = node.repetition_ == 1;
      column.max_length_ = 0;
      file_schema_.push_back(column);
      for (size_t j = 0; j + 1 < file_schema_.size(); ++j) {
        if (file_schema_[j].name_ == column.name_) {
          set_error(error, "duplicate parquet column names are not supported");
          return CsvFileReader::BAD_RECORD;
        }
      }
    }
    for (size_t r = 0; r < meta_.row_groups_.size(); ++r) {
      RowGroupMeta &group = meta_.row_groups_[r];
      if (group.num_rows_ > options_.max_row_group_rows_) {
        set_error(error, "parquet row group exceeds its configured row limit");
        return CsvFileReader::LIMIT_EXCEEDED;
      }
      if (group.columns_.size() != file_schema_.size()) {
        set_error(error, "parquet row group column count does not match schema");
        return CsvFileReader::BAD_RECORD;
      }
      if (group.num_rows_ > std::numeric_limits<int64_t>::max() - row_count) {
        set_error(error, "parquet row count overflows");
        return CsvFileReader::BAD_RECORD;
      }
      row_count += group.num_rows_;
      for (size_t c = 0; c < group.columns_.size(); ++c) {
        const ColumnMeta &chunk = group.columns_[c];
        if (chunk.path_.size() != 1 || chunk.path_[0] != file_schema_[c].name_ ||
            chunk.physical_ != meta_.schema_[c + 1].physical_ || chunk.num_values_ != group.num_rows_) {
          set_error(error, "parquet row group metadata is inconsistent with its flat schema");
          return CsvFileReader::BAD_RECORD;
        }
        if (chunk.total_compressed_ > options_.max_column_chunk_bytes_) {
          set_error(error, "parquet column chunk exceeds its configured limit");
          return CsvFileReader::LIMIT_EXCEEDED;
        }
      }
    }
    if (row_count != meta_.num_rows_) {
      set_error(error, "parquet footer row count is inconsistent");
      return CsvFileReader::BAD_RECORD;
    }
    return CsvFileReader::OK;
  }

  Status select_columns(const std::vector<FileColumnSchema> &requested, std::string &error)
  {
    std::vector<std::string> names;
    if (!options_.projected_columns_.empty()) {
      names = options_.projected_columns_;
    } else if (!requested.empty()) {
      for (size_t i = 0; i < requested.size(); ++i) names.push_back(requested[i].name_);
    } else {
      for (size_t i = 0; i < file_schema_.size(); ++i) names.push_back(file_schema_[i].name_);
    }
    selected_.clear();
    output_schema_.clear();
    for (size_t i = 0; i < names.size(); ++i) {
      size_t found = file_schema_.size();
      for (size_t j = 0; j < file_schema_.size(); ++j) if (file_schema_[j].name_ == names[i]) { found = j; break; }
      if (found == file_schema_.size() || std::find(selected_.begin(), selected_.end(), found) != selected_.end()) {
        set_error(error, "parquet projection contains an unknown or duplicate column");
        return CsvFileReader::INVALID_ARGUMENT;
      }
      if (!requested.empty()) {
        bool matched = false;
        for (size_t j = 0; j < requested.size(); ++j) {
          if (requested[j].name_ == names[i]) {
            if (requested[j].type_ != file_schema_[found].type_ ||
                requested[j].nullable_ != file_schema_[found].nullable_) {
              set_error(error, "parquet schema changed between inference and open");
              return CsvFileReader::FILE_CHANGED;
            }
            matched = true;
            break;
          }
        }
        if (!matched && !options_.projected_columns_.empty()) {
          set_error(error, "parquet projection was not present in the inferred schema");
          return CsvFileReader::INVALID_ARGUMENT;
        }
      }
      selected_.push_back(found);
      output_schema_.push_back(file_schema_[found]);
    }
    return CsvFileReader::OK;
  }

  Status open_file(const std::string &path,
                   const ParquetFileOptions &options,
                   const std::vector<FileColumnSchema> &schema,
                   const FileFingerprint *expected,
                   std::string &error)
  {
    error.clear();
    if (path.empty() || options.max_footer_bytes_ <= 0 || options.max_page_bytes_ <= 0 ||
        options.max_column_chunk_bytes_ <= 0 || options.max_row_group_bytes_ <= 0 || options.max_dictionary_entries_ <= 0 ||
        options.max_row_group_rows_ <= 0 || options.max_columns_ <= 0 || options.max_value_bytes_ <= 0) {
      set_error(error, "invalid parquet reader options");
      return CsvFileReader::INVALID_ARGUMENT;
    }
    std::string ignored;
    close_file(ignored);
    fd_ = open_file_readonly_no_symlinks(path, error);
    if (fd_ < 0) {
      return CsvFileReader::IO_ERROR;
    }
    struct stat st;
    if (fstat(fd_, &st) != 0 || !S_ISREG(st.st_mode)) {
      set_error(error, "parquet input is not a regular file");
      ::close(fd_);
      fd_ = -1;
      return CsvFileReader::IO_ERROR;
    }
    fingerprint_ = fingerprint_from_stat(st);
    if (expected != NULL && fingerprint_ != *expected) {
      set_error(error, "parquet file changed after schema inference");
      ::close(fd_);
      fd_ = -1;
      return CsvFileReader::FILE_CHANGED;
    }
    path_ = path;
    options_ = options;
    Status status = parse_footer(error);
    if (status == CsvFileReader::OK) status = select_columns(schema, error);
    if (status != CsvFileReader::OK) {
      ::close(fd_);
      fd_ = -1;
      return status;
    }
    row_group_index_ = 0;
    row_index_ = 0;
    record_number_ = 0;
    columns_.clear();
    open_ = true;
    return CsvFileReader::OK;
  }

  Status close_file(std::string &error)
  {
    error.clear();
    Status status = CsvFileReader::OK;
    if (fd_ >= 0 && ::close(fd_) != 0) {
      error = std::string("cannot close parquet file: ") + std::strerror(errno);
      status = CsvFileReader::IO_ERROR;
    }
    fd_ = -1;
    open_ = false;
    columns_.clear();
    row_group_index_ = 0;
    row_index_ = 0;
    record_number_ = 0;
    return status;
  }

  bool decode_plain_one(const unsigned char *data,
                        size_t size,
                        size_t &pos,
                        const SchemaNode &node,
                        std::string &value) const
  {
    if (node.physical_ == PT_BOOLEAN) return false;
    if (node.physical_ == PT_INT32) {
      int32_t raw = 0;
      if (!read_i32_le(data, size, pos, raw)) return false;
      value = node.annotation_ == ANN_DATE ? format_date(raw) : std::to_string(raw);
      return true;
    }
    if (node.physical_ == PT_INT64) {
      int64_t raw = 0;
      if (!read_i64_le(data, size, pos, raw)) return false;
      if (node.annotation_ == ANN_TIMESTAMP_MILLIS) value = format_timestamp(raw, 1000);
      else if (node.annotation_ == ANN_TIMESTAMP_MICROS) value = format_timestamp(raw, 1000000);
      else value = std::to_string(raw);
      return true;
    }
    if (node.physical_ == PT_FLOAT) {
      int32_t bits = 0;
      if (!read_i32_le(data, size, pos, bits)) return false;
      float raw = 0;
      std::memcpy(&raw, &bits, sizeof(raw));
      std::ostringstream out;
      out << std::setprecision(std::numeric_limits<float>::max_digits10) << raw;
      value = out.str();
      return true;
    }
    if (node.physical_ == PT_DOUBLE) {
      int64_t bits = 0;
      if (!read_i64_le(data, size, pos, bits)) return false;
      double raw = 0;
      std::memcpy(&raw, &bits, sizeof(raw));
      std::ostringstream out;
      out << std::setprecision(std::numeric_limits<double>::max_digits10) << raw;
      value = out.str();
      return true;
    }
    if (node.physical_ == PT_BYTE_ARRAY) {
      int32_t length = 0;
      if (!read_i32_le(data, size, pos, length) || length < 0 || length > options_.max_value_bytes_ ||
          static_cast<size_t>(length) > size - pos) return false;
      value.assign(reinterpret_cast<const char *>(data + pos), static_cast<size_t>(length));
      pos += static_cast<size_t>(length);
      return node.annotation_ != ANN_UTF8 || valid_utf8(value);
    }
    return false;
  }

  bool decode_plain(const unsigned char *data,
                    size_t size,
                    size_t count,
                    const SchemaNode &node,
                    std::vector<std::string> &values) const
  {
    values.clear();
    values.reserve(count);
    if (node.physical_ == PT_BOOLEAN) {
      if ((count + 7) / 8 > size) return false;
      for (size_t i = 0; i < count; ++i) values.push_back((data[i / 8] >> (i % 8)) & 1U ? "1" : "0");
      return (count + 7) / 8 == size;
    }
    size_t pos = 0;
    for (size_t i = 0; i < count; ++i) {
      std::string value;
      if (!decode_plain_one(data, size, pos, node, value)) return false;
      values.push_back(value);
    }
    return pos == size;
  }

  Status decode_column(size_t row_group, size_t column_index, std::vector<Cell> &output, std::string &error)
  {
    const RowGroupMeta &group = meta_.row_groups_[row_group];
    const ColumnMeta &chunk = group.columns_[column_index];
    const SchemaNode &node = meta_.schema_[column_index + 1];
    int64_t start = chunk.data_offset_;
    if (chunk.dictionary_offset_ >= 0 && chunk.dictionary_offset_ < start) start = chunk.dictionary_offset_;
    if (start < 4 || chunk.total_compressed_ < 0 || start > fingerprint_.size_ ||
        chunk.total_compressed_ > fingerprint_.size_ - start) {
      set_error(error, "parquet column chunk lies outside the file");
      return CsvFileReader::BAD_RECORD;
    }
    const int64_t end = start + chunk.total_compressed_;
    int64_t offset = start;
    std::vector<std::string> dictionary;
    bool dictionary_seen = false;
    output.clear();
    if (group.num_rows_ > options_.max_row_group_bytes_ / static_cast<int64_t>(sizeof(Cell))) {
      set_error(error, "decoded parquet column exceeds its configured memory limit");
      return CsvFileReader::LIMIT_EXCEEDED;
    }
    output.reserve(static_cast<size_t>(group.num_rows_));
    int64_t decoded_bytes = group.num_rows_ * static_cast<int64_t>(sizeof(Cell));
    while (offset < end && output.size() < static_cast<size_t>(group.num_rows_)) {
      const size_t header_read = static_cast<size_t>(std::min<int64_t>(65536, end - offset));
      std::vector<unsigned char> header(header_read);
      Status status = pread_exact(offset, header.data(), header.size(), error);
      if (status != CsvFileReader::OK) return status;
      PageHeader page;
      size_t header_size = 0;
      if (!parse_page_header(header.data(), header.size(), page, header_size) || header_size == 0 ||
          page.compressed_ > options_.max_page_bytes_ || page.uncompressed_ > options_.max_page_bytes_ ||
          header_size > static_cast<uint64_t>(end - offset) || page.compressed_ > end - offset - static_cast<int64_t>(header_size)) {
        set_error(error, "invalid parquet page header or page size limit exceeded");
        return CsvFileReader::BAD_RECORD;
      }
      offset += static_cast<int64_t>(header_size);
      std::vector<unsigned char> compressed(static_cast<size_t>(page.compressed_));
      status = pread_exact(offset, compressed.data(), compressed.size(), error);
      if (status != CsvFileReader::OK) return status;
      offset += page.compressed_;
      if (page.type_ != 0 && page.type_ != 2 && page.type_ != 3) {
        continue;
      }

      std::vector<unsigned char> uncompressed;
      const unsigned char *payload = compressed.data();
      size_t payload_size = compressed.size();
      if (page.type_ == 3) {
        if (page.rep_bytes_ < 0 || page.def_bytes_ < 0 ||
            static_cast<int64_t>(page.rep_bytes_) + page.def_bytes_ > page.compressed_ ||
            static_cast<int64_t>(page.rep_bytes_) + page.def_bytes_ > page.uncompressed_) {
          set_error(error, "invalid parquet data page v2 level lengths");
          return CsvFileReader::BAD_RECORD;
        }
        const size_t levels = static_cast<size_t>(page.rep_bytes_ + page.def_bytes_);
        if (chunk.codec_ == 0 || !page.v2_compressed_) {
          if (compressed.size() != static_cast<size_t>(page.uncompressed_)) {
            set_error(error, "invalid uncompressed parquet data page v2 size");
            return CsvFileReader::BAD_RECORD;
          }
        } else if (chunk.codec_ == 1) {
          std::vector<unsigned char> values;
          if (!snappy_decompress(compressed.data() + levels, compressed.size() - levels,
                                 static_cast<size_t>(page.uncompressed_) - levels, values)) {
            set_error(error, "invalid parquet Snappy page");
            return CsvFileReader::BAD_RECORD;
          }
          uncompressed.insert(uncompressed.end(), compressed.begin(), compressed.begin() + levels);
          uncompressed.insert(uncompressed.end(), values.begin(), values.end());
          payload = uncompressed.data();
          payload_size = uncompressed.size();
        } else {
          set_error(error, "unsupported parquet compression codec");
          return CsvFileReader::BAD_RECORD;
        }
      } else if (chunk.codec_ == 0) {
        if (compressed.size() != static_cast<size_t>(page.uncompressed_)) {
          set_error(error, "invalid uncompressed parquet page size");
          return CsvFileReader::BAD_RECORD;
        }
      } else if (chunk.codec_ == 1) {
        if (!snappy_decompress(compressed.data(), compressed.size(), static_cast<size_t>(page.uncompressed_), uncompressed)) {
          set_error(error, "invalid parquet Snappy page");
          return CsvFileReader::BAD_RECORD;
        }
        payload = uncompressed.data();
        payload_size = uncompressed.size();
      } else {
        set_error(error, "unsupported parquet compression codec");
        return CsvFileReader::BAD_RECORD;
      }

      if (page.type_ == 2) {
        if (dictionary_seen || !output.empty() || page.dict_values_ < 0 ||
            page.dict_values_ > options_.max_dictionary_entries_ || page.encoding_ != ENC_PLAIN ||
            !decode_plain(payload, payload_size, static_cast<size_t>(page.dict_values_), node, dictionary)) {
          set_error(error, "invalid or unsupported parquet dictionary page");
          return CsvFileReader::BAD_RECORD;
        }
        dictionary_seen = true;
        continue;
      }
      if (page.num_values_ < 0 || output.size() + static_cast<size_t>(page.num_values_) > static_cast<size_t>(group.num_rows_)) {
        set_error(error, "invalid parquet data page value count");
        return CsvFileReader::BAD_RECORD;
      }
      size_t pos = 0;
      std::vector<uint32_t> definitions(static_cast<size_t>(page.num_values_), 1);
      if (node.repetition_ == 1) {
        size_t level_size = 0;
        if (page.type_ == 0) {
          int32_t encoded_size = 0;
          if (page.def_encoding_ != ENC_RLE || !read_i32_le(payload, payload_size, pos, encoded_size) || encoded_size < 0 ||
              static_cast<size_t>(encoded_size) > payload_size - pos) {
            set_error(error, "invalid parquet definition levels");
            return CsvFileReader::BAD_RECORD;
          }
          level_size = static_cast<size_t>(encoded_size);
        } else {
          if (page.rep_bytes_ != 0 || page.def_bytes_ < 0 || static_cast<size_t>(page.def_bytes_) > payload_size) {
            set_error(error, "nested parquet data page v2 is not supported");
            return CsvFileReader::BAD_RECORD;
          }
          level_size = static_cast<size_t>(page.def_bytes_);
        }
        size_t consumed = 0;
        if (!decode_hybrid(payload + pos,
                           level_size,
                           1,
                           static_cast<size_t>(page.num_values_),
                           definitions,
                           consumed)
            || consumed != level_size) {
          set_error(error, "invalid parquet definition level stream");
          return CsvFileReader::BAD_RECORD;
        }
        pos += level_size;
      } else if (page.type_ == 3) {
        if (page.rep_bytes_ != 0 || page.def_bytes_ != 0) {
          set_error(error, "unexpected levels for required parquet column");
          return CsvFileReader::BAD_RECORD;
        }
      }
      size_t non_null = 0;
      for (size_t i = 0; i < definitions.size(); ++i) {
        if (definitions[i] > 1) { set_error(error, "invalid parquet definition level"); return CsvFileReader::BAD_RECORD; }
        non_null += definitions[i] == 1;
      }
      if (page.type_ == 3 &&
          (page.v2_num_rows_ != page.num_values_ ||
           page.v2_num_nulls_ != page.num_values_ - static_cast<int32_t>(non_null))) {
        set_error(error, "parquet data page v2 row or null count is inconsistent");
        return CsvFileReader::BAD_RECORD;
      }
      std::vector<std::string> values;
      if (page.encoding_ == ENC_PLAIN) {
        if (!decode_plain(payload + pos, payload_size - pos, non_null, node, values)) {
          set_error(error, "invalid parquet PLAIN value stream");
          return CsvFileReader::BAD_RECORD;
        }
      } else if (page.encoding_ == ENC_RLE && node.physical_ == PT_BOOLEAN) {
        int32_t encoded_size = 0;
        if (!read_i32_le(payload, payload_size, pos, encoded_size) || encoded_size < 0 ||
            static_cast<size_t>(encoded_size) != payload_size - pos) {
          set_error(error, "invalid parquet RLE boolean stream length");
          return CsvFileReader::BAD_RECORD;
        }
        std::vector<uint32_t> booleans;
        size_t consumed = 0;
        if (!decode_hybrid(payload + pos,
                           static_cast<size_t>(encoded_size),
                           1,
                           non_null,
                           booleans,
                           consumed)
            || consumed != static_cast<size_t>(encoded_size)) {
          set_error(error, "invalid parquet RLE boolean stream");
          return CsvFileReader::BAD_RECORD;
        }
        for (size_t i = 0; i < booleans.size(); ++i) {
          if (booleans[i] > 1) {
            set_error(error, "invalid parquet boolean value");
            return CsvFileReader::BAD_RECORD;
          }
          values.push_back(booleans[i] == 0 ? "0" : "1");
        }
      } else if (page.encoding_ == ENC_PLAIN_DICTIONARY || page.encoding_ == ENC_RLE_DICTIONARY) {
        if (dictionary.empty() || pos >= payload_size) {
          set_error(error, "parquet dictionary data page has no dictionary");
          return CsvFileReader::BAD_RECORD;
        }
        const int width = payload[pos++];
        if (width < bit_width_for(static_cast<uint32_t>(dictionary.size() - 1)) || width > 32) {
          set_error(error, "invalid parquet dictionary index width");
          return CsvFileReader::BAD_RECORD;
        }
        std::vector<uint32_t> indices;
        size_t consumed = 0;
        if (!decode_hybrid(payload + pos, payload_size - pos, width, non_null, indices, consumed) ||
            consumed != payload_size - pos) {
          set_error(error, "invalid parquet dictionary index stream");
          return CsvFileReader::BAD_RECORD;
        }
        for (size_t i = 0; i < indices.size(); ++i) {
          if (indices[i] >= dictionary.size()) {
            set_error(error, "parquet dictionary index is out of range");
            return CsvFileReader::BAD_RECORD;
          }
          values.push_back(dictionary[indices[i]]);
        }
      } else {
        set_error(error, "unsupported parquet value encoding");
        return CsvFileReader::BAD_RECORD;
      }
      size_t value_index = 0;
      for (size_t i = 0; i < definitions.size(); ++i) {
        Cell cell;
        if (definitions[i] == 1) {
          cell.null_ = false;
          cell.value_.swap(values[value_index++]);
          if (cell.value_.size() > static_cast<size_t>(options_.max_row_group_bytes_ - decoded_bytes)) {
            set_error(error, "decoded parquet column exceeds its configured memory limit");
            return CsvFileReader::LIMIT_EXCEEDED;
          }
          decoded_bytes += static_cast<int64_t>(cell.value_.size());
        }
        output.push_back(cell);
      }
    }
    if (output.size() != static_cast<size_t>(group.num_rows_)) {
      set_error(error, "parquet column ended before its row group");
      return CsvFileReader::BAD_RECORD;
    }
    return CsvFileReader::OK;
  }

  Status load_row_group(std::string &error)
  {
    if (row_group_index_ >= meta_.row_groups_.size()) return CsvFileReader::END;
    columns_.clear();
    columns_.resize(selected_.size());
    int64_t retained_bytes = 0;
    for (size_t i = 0; i < selected_.size(); ++i) {
      Status status = decode_column(row_group_index_, selected_[i], columns_[i], error);
      if (status != CsvFileReader::OK) { columns_.clear(); return status; }
      if (columns_[i].size() > static_cast<size_t>(std::numeric_limits<int64_t>::max() / sizeof(Cell))) {
        set_error(error, "decoded parquet row group exceeds its configured memory limit");
        columns_.clear();
        return CsvFileReader::LIMIT_EXCEEDED;
      }
      const int64_t cell_bytes = static_cast<int64_t>(columns_[i].size() * sizeof(Cell));
      if (cell_bytes > options_.max_row_group_bytes_ - std::min(retained_bytes, options_.max_row_group_bytes_)) {
        set_error(error, "decoded parquet row group exceeds its configured memory limit");
        columns_.clear();
        return CsvFileReader::LIMIT_EXCEEDED;
      }
      retained_bytes += cell_bytes;
      for (size_t j = 0; j < columns_[i].size(); ++j) {
        const size_t remaining = static_cast<size_t>(options_.max_row_group_bytes_ - retained_bytes);
        if (columns_[i][j].value_.size() > remaining) {
          set_error(error, "decoded parquet row group exceeds its configured memory limit");
          columns_.clear();
          return CsvFileReader::LIMIT_EXCEEDED;
        }
        retained_bytes += static_cast<int64_t>(columns_[i][j].value_.size());
      }
    }
    row_index_ = 0;
    return CsvFileReader::OK;
  }

  Status next_row(std::vector<std::string> &fields, std::vector<bool> &is_null, std::string &error)
  {
    error.clear();
    fields.clear();
    is_null.clear();
    if (!open_) { set_error(error, "parquet reader is not open"); return CsvFileReader::INVALID_ARGUMENT; }
    for (;;) {
      if (row_group_index_ >= meta_.row_groups_.size()) {
        const Status status = check_unchanged(error);
        return status == CsvFileReader::OK ? CsvFileReader::END : status;
      }
      const RowGroupMeta &group = meta_.row_groups_[row_group_index_];
      if (columns_.empty() && !selected_.empty()) {
        Status status = load_row_group(error);
        if (status != CsvFileReader::OK) return status;
      }
      if (row_index_ < static_cast<size_t>(group.num_rows_)) {
        fields.reserve(columns_.size());
        is_null.reserve(columns_.size());
        for (size_t i = 0; i < columns_.size(); ++i) {
          fields.push_back(columns_[i][row_index_].value_);
          is_null.push_back(columns_[i][row_index_].null_);
        }
        ++row_index_;
        ++record_number_;
        return check_unchanged(error);
      }
      ++row_group_index_;
      row_index_ = 0;
      columns_.clear();
    }
  }

  int fd_;
  std::string path_;
  ParquetFileOptions options_;
  FileFingerprint fingerprint_;
  FileMeta meta_;
  std::vector<FileColumnSchema> file_schema_;
  std::vector<FileColumnSchema> output_schema_;
  std::vector<size_t> selected_;
  std::vector<std::vector<Cell> > columns_;
  size_t row_group_index_;
  size_t row_index_;
  int64_t record_number_;
  bool open_;
};

ParquetFileOptions::ParquetFileOptions()
    : max_footer_bytes_(16 * 1024 * 1024),
      max_page_bytes_(64 * 1024 * 1024),
      max_column_chunk_bytes_(256 * 1024 * 1024),
      max_row_group_bytes_(256 * 1024 * 1024),
      max_dictionary_entries_(1024 * 1024),
      max_row_group_rows_(4 * 1024 * 1024),
      max_columns_(1024),
      max_value_bytes_(16 * 1024 * 1024)
{}

ParquetFileReader::ParquetFileReader() : impl_(new Impl()) {}

ParquetFileReader::~ParquetFileReader()
{
  if (impl_ != NULL) {
    std::string ignored;
    impl_->close_file(ignored);
    delete impl_;
    impl_ = NULL;
  }
}

ParquetFileReader::Status ParquetFileReader::infer(const std::string &path,
                                                  const ParquetFileOptions &options,
                                                  std::vector<FileColumnSchema> &schema,
                                                  FileFingerprint &fingerprint,
                                                  std::string &error)
{
  schema.clear();
  ParquetFileReader reader;
  const std::vector<FileColumnSchema> requested;
  Status status = reader.open(path, options, requested, NULL, error);
  if (status != CsvFileReader::OK) return status;
  schema = reader.impl_->output_schema_;
  fingerprint = reader.impl_->fingerprint_;
  std::vector<std::string> fields;
  std::vector<bool> nulls;
  while ((status = reader.next(fields, nulls, error)) == CsvFileReader::OK) {
    for (size_t i = 0; i < fields.size(); ++i) {
      if (!nulls[i]) schema[i].max_length_ = std::max<int64_t>(schema[i].max_length_, fields[i].size());
    }
  }
  std::string close_error;
  const Status close_status = reader.close(close_error);
  if (status == CsvFileReader::END) status = close_status;
  if (status != CsvFileReader::OK && status != CsvFileReader::END && error.empty()) error = close_error;
  return status == CsvFileReader::END ? CsvFileReader::OK : status;
}

ParquetFileReader::Status ParquetFileReader::open(const std::string &path,
                                                 const ParquetFileOptions &options,
                                                 const std::vector<FileColumnSchema> &schema,
                                                 const FileFingerprint *expected,
                                                 std::string &error)
{
  return impl_->open_file(path, options, schema, expected, error);
}

ParquetFileReader::Status ParquetFileReader::next(std::vector<std::string> &fields,
                                                 std::vector<bool> &is_null,
                                                 std::string &error)
{
  return impl_->next_row(fields, is_null, error);
}

ParquetFileReader::Status ParquetFileReader::rescan(std::string &error)
{
  if (!impl_->open_) { set_error(error, "parquet reader is not open"); return CsvFileReader::INVALID_ARGUMENT; }
  const std::string path = impl_->path_;
  const ParquetFileOptions options = impl_->options_;
  const std::vector<FileColumnSchema> schema = impl_->output_schema_;
  const FileFingerprint expected = impl_->fingerprint_;
  return impl_->open_file(path, options, schema, &expected, error);
}

ParquetFileReader::Status ParquetFileReader::close(std::string &error)
{
  return impl_->close_file(error);
}

const FileFingerprint &ParquetFileReader::fingerprint() const
{
  return impl_->fingerprint_;
}

int64_t ParquetFileReader::record_number() const
{
  return impl_->record_number_;
}

} // namespace sql
} // namespace oceanbase
