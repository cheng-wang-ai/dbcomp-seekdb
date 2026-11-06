"""Offline tests for multi_fts_family_catalog.

NS/NN/SS and COPY fixtures are synthetic. CAPTURED_LEGACY is a minimal embedded
excerpt of CI 42283349692, artifact SHA256 0381b0dac685d3d548522fd792914bd2e3716a466beac1c8318c80350305c139.
The captured excerpt lacks generated expressions; any added expression is a
synthetic enrichment, not evidence from that run. No test executes live SQL.
"""

from __future__ import annotations

from copy import deepcopy
from pathlib import Path
import sys
import unittest


HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import direct_pk_correctness_probe as base  # noqa: E402
import multi_fts_family_catalog as catalog  # noqa: E402


CAPTURED_ARTIFACT_SHA256 = "0381b0dac685d3d548522fd792914bd2e3716a466beac1c8318c80350305c139"
VIRTUAL = catalog.VIRTUAL_GENERATED_FLAG


def column(column_id, name, *, position=0, index_position=0, obj_type=base.VARCHAR_TYPE,
           length=0, nullable=1, hidden=0, collation=45, flags=0, schema_version=1):
    return {"id": column_id, "name": name, "position": position,
            "index_position": index_position, "type": obj_type, "length": length,
            "nullable": nullable, "hidden": hidden, "collation": collation,
            "flags": flags, "schema_version": schema_version}


def aux(table_id, base_id, name, index_type, columns=(), *, database_id=10,
        status=2, table_type=5, rowkey_column_num=0):
    return {"id": table_id, "name": name, "database_id": database_id,
            "data_table_id": base_id, "table_type": table_type, "status": status,
            "index_type": index_type, "rowkey_column_num": rowkey_column_num,
            "schema_version": 1, "columns": tuple(columns)}


def show_row(table, key, seq, source, *, kind="FULLTEXT", status="available"):
    return (table, "1", key, str(seq), source, "A", "0", "", "", "",
            kind, status)


def source(column_id, name, length=65535, collation=45):
    return column(column_id, name, obj_type=28, length=length, nullable=0,
                  collation=collation)


def expression_hex(*sources):
    return ("WORD_SEGMENT(" + ", ".join(base.ident(name) for name in sources) + ")").encode().hex()


def base_word(column_id, name, source_length=65535, collation=45, *, sources=()):
    result = column(column_id, name, obj_type=base.VARCHAR_TYPE, length=source_length,
                    nullable=1, hidden=1, collation=collation,
                    flags=VIRTUAL | base.WORD_FLAG)
    if sources:
        result["cur_default_value_hex"] = expression_hex(*sources)
    return result


def base_doc(column_id=19):
    return column(column_id, "__doc_id", obj_type=base.VARCHAR_TYPE, length=16,
                  nullable=0, hidden=1, collation=base.BINARY_COLLATION,
                  flags=VIRTUAL | base.DOC_ID_FLAG)


def pair(base_id, logical_name, inverse_id, docword_id, doc_id, word_id, kind,
         *, pk_type=base.INT_TYPE, word_length=16384, database_id=10,
         word_nullable=1, inverse_type=13, docword_type=14):
    if kind == "sequence":
        doc = dict(obj_type=base.VARCHAR_TYPE, length=16, nullable=0,
                   collation=base.BINARY_COLLATION, flags=base.DOC_ID_FLAG)
    else:
        doc = dict(obj_type=pk_type, length=8, nullable=0,
                   collation=base.BINARY_COLLATION, flags=base.DIRECT_FLAG)
    word = dict(obj_type=base.VARCHAR_TYPE, length=word_length, nullable=word_nullable,
                hidden=0, collation=45, flags=base.WORD_FLAG)
    inverse_name = f"__idx_{base_id}_{logical_name}"
    inverse = aux(inverse_id, base_id, inverse_name, inverse_type,
                  (column(word_id, "__word", position=1, **word),
                   column(doc_id, "__doc", position=2, **doc)),
                  database_id=database_id, rowkey_column_num=2)
    docword = aux(docword_id, base_id, inverse_name + "_fts_doc_word", docword_type,
                  (column(doc_id, "__doc", position=1, **doc),
                   column(word_id, "__word", position=2, **word)),
                  database_id=database_id, rowkey_column_num=2)
    return inverse, docword


def fixture(kind="NS", *, unsigned=False, base_id=100, database_id=10):
    table = "docs"
    pk_type = base.UINT_TYPE if unsigned else base.INT_TYPE
    base_row = {"id": base_id, "database_id": database_id, "name": table,
                "table_type": 0, "schema_version": 1}
    columns = [column(16, "id", position=1, obj_type=pk_type, length=8,
                      nullable=0, collation=base.BINARY_COLLATION),
               source(17, "body_n"), source(18, "body_s")]
    all_aux = [aux(base_id + 90, base_id, f"__AUX_LOB_META_{base_id}_", 0, (),
                   database_id=database_id, table_type=7)]
    expected = []
    show = []
    next_id = base_id + 100
    next_word = 20
    if "N" in kind:
        count = kind.count("N")
        for offset in range(count):
            logical = f"n{offset + 1}"
            src = "body_n" if offset == 0 else "body_s"
            columns.append(base_word(next_word, f"__word_{logical}", sources=(src,)))
            all_aux.extend(pair(base_id, logical, next_id, next_id + 1, 16, next_word,
                                "native_unsigned" if unsigned else "native_signed",
                                pk_type=pk_type, database_id=database_id))
            expected.append(catalog.ExpectedFamily(
                logical, "native_unsigned" if unsigned else "native_signed", (src,)))
            show.append(show_row(table, logical, 1, src))
            next_id += 2
            next_word += 1
    if "S" in kind:
        columns.append(base_doc())
        count = kind.count("S")
        for offset in range(count):
            logical = f"s{offset + 1}"
            src = "body_s" if offset == 0 else "body_n"
            columns.append(base_word(next_word, f"__word_{logical}", sources=(src,)))
            all_aux.extend(pair(base_id, logical, next_id, next_id + 1, 19, next_word,
                                "sequence", pk_type=pk_type, database_id=database_id))
            expected.append(catalog.ExpectedFamily(logical, "sequence", (src,)))
            show.append(show_row(table, logical, 1, src))
            next_id += 2
            next_word += 1
        all_aux.extend((aux(next_id, base_id, f"__idx_{base_id}_fts_rowkey_doc", 11,
                            (column(16, "id", position=1, obj_type=pk_type, nullable=0),),
                            database_id=database_id, status=2, rowkey_column_num=1),
                        aux(next_id + 1, base_id, f"__idx_{base_id}_fts_doc_rowkey", 12,
                            (column(19, "doc", position=1, obj_type=base.VARCHAR_TYPE,
                                    length=16, nullable=0, collation=base.BINARY_COLLATION,
                                    flags=base.DOC_ID_FLAG),),
                            database_id=database_id, status=2, rowkey_column_num=1)))
    return base_row, columns, all_aux, show, expected


def hidden_fixture(*, with_sequence=False):
    values = fixture("NS" if with_sequence else "N")
    values[1][0] = column(
        catalog.HIDDEN_PK_COLUMN_ID, catalog.HIDDEN_PK_COLUMN_NAME,
        position=1, obj_type=base.UINT_TYPE, length=8, nullable=0, hidden=1,
        collation=base.BINARY_COLLATION)
    for aux_row in values[2]:
        if aux_row["index_type"] in {13, 14}:
            direct_docs = [col for col in aux_row["columns"]
                           if col["flags"] & base.DIRECT_FLAG]
            if direct_docs:
                direct_docs[0].update(
                    id=catalog.HIDDEN_PK_COLUMN_ID,
                    name=catalog.HIDDEN_PK_COLUMN_NAME,
                    type=base.UINT_TYPE, flags=0)
    values[4][0] = catalog.ExpectedFamily(
        "n1", "hidden_increment", ("body_n",))
    return values


def copy_window_fixture(kind="native_signed"):
    if kind == "hidden_increment":
        values = hidden_fixture()
    else:
        values = fixture("N", unsigned=kind == "native_unsigned")
    inverse = next(row for row in values[2] if row["index_type"] == 13)
    docword = next(row for row in values[2] if row["index_type"] == 14)
    inverse["status"] = catalog.AVAILABLE_STATUS
    docword["status"] = catalog.UNAVAILABLE_STATUS
    return values[0], values[1], values[2], values[4][0], inverse["id"], docword["id"]


def resolve_fixture(values, source_identities=None):
    return catalog.resolve_multi_fts_families(*values, source_identities=source_identities)


class PositiveResolutionTests(unittest.TestCase):
    def test_hidden_increment_family_has_no_mapping(self):
        result = resolve_fixture(hidden_fixture())
        self.assertEqual([family.kind for family in result.families],
                         ["hidden_increment"])
        self.assertEqual(result.families[0].doc_id_column_id,
                         catalog.HIDDEN_PK_COLUMN_ID)
        self.assertEqual(result.mapping_table_ids, ())

    def test_hidden_increment_and_sequence_share_only_sequence_mappings(self):
        result = resolve_fixture(hidden_fixture(with_sequence=True))
        self.assertEqual([family.kind for family in result.families],
                         ["hidden_increment", "sequence"])
        self.assertEqual(len(result.mapping_table_ids), 2)

    def test_composite_primary_key_is_valid_for_sequence_family(self):
        values = fixture("S")
        values[1].append(column(30, "pk2", position=2, obj_type=base.INT_TYPE,
                                nullable=0, collation=base.BINARY_COLLATION))
        result = resolve_fixture(values)
        self.assertEqual(result.families[0].kind, "sequence")

    def test_synthetic_ns_keeps_generated_doc_and_native_identity_separate(self):
        values = fixture("NS")
        original_columns = deepcopy(values[1])
        original_aux = deepcopy(values[2])
        result = resolve_fixture(values)
        self.assertTrue(result.verified)
        self.assertEqual([family.kind for family in result.families],
                         ["native_signed", "sequence"])
        self.assertEqual([family.doc_id_column_id for family in result.families], [16, 19])
        self.assertEqual(len(result.mapping_table_ids), 2)
        self.assertTrue(any(col["flags"] & base.DOC_ID_FLAG for col in result.base_columns))
        self.assertEqual(result.base_columns, tuple(original_columns))
        self.assertEqual(result.all_aux, tuple(original_aux))
        self.assertEqual(values[1], original_columns)
        self.assertEqual(values[2], original_aux)

    def test_synthetic_nn_signed_and_unsigned(self):
        for unsigned in (False, True):
            with self.subTest(unsigned=unsigned):
                values = fixture("NN", unsigned=unsigned)
                result = resolve_fixture(values)
                expected_kind = "native_unsigned" if unsigned else "native_signed"
                self.assertEqual([family.kind for family in result.families],
                                 [expected_kind, expected_kind])
                self.assertEqual({family.doc_id_column_id for family in result.families}, {16})
                self.assertEqual(result.mapping_table_ids, ())

    def test_synthetic_ss_has_distinct_words_and_shared_mappings(self):
        result = resolve_fixture(fixture("SS"))
        self.assertEqual([family.kind for family in result.families],
                         ["sequence", "sequence"])
        self.assertEqual(len({family.word_column_id for family in result.families}), 2)
        self.assertEqual({family.doc_id_column_id for family in result.families}, {19})
        self.assertEqual(len(result.mapping_table_ids), 2)

    def test_multicolumn_show_rows_are_one_ordered_family(self):
        base_row, columns, all_aux, _show, _expected = fixture("N")
        columns.append(source(22, "body_extra", length=1024))
        word = next(col for col in columns if col["flags"] & base.WORD_FLAG)
        word["length"] = 65535
        word["cur_default_value_hex"] = expression_hex("body_n", "body_extra")
        expected = [catalog.ExpectedFamily("n1", "native_signed", ("body_n", "body_extra"))]
        show = [show_row("docs", "n1", 2, "body_extra"),
                show_row("docs", "n1", 1, "body_n")]
        result = catalog.resolve_multi_fts_families(base_row, columns, all_aux, show, expected)
        self.assertEqual(result.families[0].user_source_columns, ("body_n", "body_extra"))

    def test_copy_destination_uses_new_identities_and_retains_all_rows(self):
        source_values = fixture("NS", base_id=100)
        destination = fixture("NS", base_id=500)
        identities = catalog.SourceIdentities(
            100, frozenset(aux_row["id"] for aux_row in source_values[2]),
            frozenset(aux_row["name"] for aux_row in source_values[2]))
        result = resolve_fixture(destination, identities)
        self.assertEqual(result.base_table_id, 500)
        self.assertTrue(all(aux_row["data_table_id"] == 500 for aux_row in result.all_aux))

    def test_captured_excerpt_requires_synthetic_expression_enrichment(self):
        self.assertEqual(len(CAPTURED_ARTIFACT_SHA256), 64)
        base_row = {"id": 500049, "database_id": 10, "name": "signed_docs",
                    "table_type": 0, "schema_version": 1}
        columns = [column(16, "id", position=1, obj_type=base.INT_TYPE, nullable=0,
                          collation=63),
                   column(17, "slot", obj_type=base.INT_TYPE, nullable=0, collation=63),
                   source(18, "body", 65535, 45), base_doc(19),
                   base_word(20, "__word_segment", 65535, 45)]
        inverse, docword = pair(500049, "fti", 500055, 500056, 19, 20, "sequence")
        all_aux = [aux(500050, 500049, "__idx_500049_uq_slot", 2, (), rowkey_column_num=1),
                   aux(500051, 500049, "__AUX_LOB_META_500051_", 0, (), table_type=7),
                   aux(500053, 500049, "__idx_500049_fts_rowkey_doc", 11, (), status=2),
                   aux(500054, 500049, "__idx_500049_fts_doc_rowkey", 12, (), status=2),
                   inverse, docword]
        args = (base_row, columns, all_aux,
                [show_row("signed_docs", "fti", 1, "body")],
                [catalog.ExpectedFamily("fti", "sequence", ("body",))])
        with self.assertRaises(base.ProbeFailure):
            catalog.resolve_multi_fts_families(*args)
        # Not present in artifact 422833: explicit synthetic source-derived input.
        columns[-1]["cur_default_value_hex"] = expression_hex("body")
        result = catalog.resolve_multi_fts_families(*args)
        self.assertEqual((result.families[0].inverse_table_id,
                          result.families[0].docword_table_id), (500055, 500056))
        self.assertEqual(result.families[0].word_column_id, 20)

    def test_same_sources_may_share_a_generated_word(self):
        values = fixture("NN")
        values[4][1] = catalog.ExpectedFamily("n2", "native_signed", ("body_n",))
        values[3][1] = show_row("docs", "n2", 1, "body_n")
        for aux_row in values[2][3:5]:
            next(col for col in aux_row["columns"] if col["flags"] & base.WORD_FLAG)["id"] = 20
        result = resolve_fixture(values)
        self.assertEqual([family.word_column_id for family in result.families], [20, 20])


class NativeCopyWindowTests(unittest.TestCase):
    def resolve(self, values):
        return catalog.resolve_native_copy_window(*values)

    def test_three_native_kinds_resolve_only_at_copy_window(self):
        for kind in ("native_signed", "native_unsigned", "hidden_increment"):
            values = copy_window_fixture(kind)
            with self.subTest(kind=kind):
                result = self.resolve(values)
                self.assertEqual(result.scope, "native catalog copy window only")
                self.assertEqual(result.family.kind, kind)
                self.assertEqual(result.family.inverse_table_id, values[4])
                self.assertEqual(result.family.docword_table_id, values[5])
                self.assertEqual(result.family.user_source_columns, ("body_n",))

    def test_wrong_bound_ids_source_flags_mappings_and_duplicates_fail(self):
        mutations = [
            lambda v: v.__setitem__(4, v[4] + 50),
            lambda v: next(col for col in v[1]
                           if col["flags"] & base.WORD_FLAG).update(
                               cur_default_value_hex=expression_hex("body_s")),
            lambda v: next(col for row in v[2] if row["index_type"] == 13
                           for col in row["columns"]
                           if col["flags"] & base.DIRECT_FLAG).update(
                               flags=base.DIRECT_FLAG | base.DOC_ID_FLAG),
            lambda v: v[2].append(aux(999, v[0]["id"],
                                      f"__idx_{v[0]['id']}_fts_rowkey_doc", 11,
                                      (), status=2)),
            lambda v: v[2].append(deepcopy(v[2][1])),
        ]
        for mutate in mutations:
            values = list(copy_window_fixture())
            mutate(values)
            with self.subTest(mutate=mutate), self.assertRaises(base.ProbeFailure):
                self.resolve(values)

    def test_aux_source_identity_and_hidden_contract_fail(self):
        for kind, mutate in (
                ("native_signed", lambda v: next(
                    col for row in v[2] if row["index_type"] == 14
                    for col in row["columns"] if col["flags"] & base.DIRECT_FLAG).update(id=99)),
                ("native_unsigned", lambda v: next(
                    col for row in v[2] if row["index_type"] == 13
                    for col in row["columns"] if col["flags"] & base.DIRECT_FLAG).update(
                        type=base.INT_TYPE)),
                ("hidden_increment", lambda v: next(
                    col for row in v[2] if row["index_type"] == 13
                    for col in row["columns"] if col["id"] == catalog.HIDDEN_PK_COLUMN_ID).update(
                        flags=base.DIRECT_FLAG))):
            values = list(copy_window_fixture(kind))
            mutate(values)
            with self.subTest(kind=kind), self.assertRaises(base.ProbeFailure):
                self.resolve(values)

    def test_state_outside_window_or_missing_family_is_boundary(self):
        for mutate in (
                lambda v: next(row for row in v[2] if row["index_type"] == 14).update(status=2),
                lambda v: v[2].remove(next(row for row in v[2] if row["index_type"] == 14)),
                lambda v: v[2].__setitem__(slice(None), [row for row in v[2]
                                                         if row["index_type"] not in {13, 14}])):
            values = list(copy_window_fixture())
            mutate(values)
            with self.subTest(mutate=mutate), self.assertRaises(base.CoverageBoundary):
                self.resolve(values)

    def test_boundary_never_hides_readable_contradictions(self):
        values = list(copy_window_fixture())
        docword = next(row for row in values[2] if row["index_type"] == 14)
        docword["status"] = 2
        docword["columns"][0]["id"] = 99
        with self.assertRaises(base.ProbeFailure):
            self.resolve(values)

        values = list(copy_window_fixture())
        values[2].remove(next(row for row in values[2] if row["index_type"] == 14))
        inverse = next(row for row in values[2] if row["index_type"] == 13)
        inverse["columns"][1]["flags"] = base.DIRECT_FLAG | base.DOC_ID_FLAG
        with self.assertRaises(base.ProbeFailure):
            self.resolve(values)

    def test_error_or_unknown_status_is_failure_even_when_other_half_is_missing(self):
        for status in (5, 6, 7, -1, 8):
            values = list(copy_window_fixture())
            inverse = next(row for row in values[2] if row["index_type"] == 13)
            inverse["status"] = status
            if status == 5:
                values[2].remove(next(row for row in values[2]
                                      if row["index_type"] == 14))
            with self.subTest(status=status), self.assertRaises(base.ProbeFailure):
                self.resolve(values)

    def test_unexpected_second_fts_family_and_programmer_contract_fail(self):
        values = list(copy_window_fixture())
        extra_inverse, extra_docword = pair(
            values[0]["id"], "extra", 900, 901, 16, 20, "native_signed")
        values[2].extend((extra_inverse, extra_docword))
        with self.assertRaises(base.ProbeFailure):
            self.resolve(values)
        values = list(copy_window_fixture())
        values[3] = catalog.ExpectedFamily("n1", "sequence", ("body_n",))
        with self.assertRaises(ValueError):
            self.resolve(values)


class FailureMatrixTests(unittest.TestCase):
    def setUp(self):
        self.values = fixture("NS")

    def assert_failure(self, mutate):
        values = deepcopy(self.values)
        mutate(values)
        with self.assertRaises(base.ProbeFailure):
            resolve_fixture(values)

    def test_missing_and_duplicate_pairs_fail(self):
        mutations = [
            lambda v: v[2].pop(1),
            lambda v: v[2].append(deepcopy(v[2][1])),
            lambda v: v[2].pop(2),
            lambda v: v[2].append({**deepcopy(v[2][2]), "id": 999}),
        ]
        for mutate in mutations:
            with self.subTest(mutate=mutate):
                self.assert_failure(mutate)

    def test_name_type_status_owner_and_rowkey_count_fail(self):
        mutations = [
            lambda v: v[2][1].update(name="__idx_100_wrong"),
            lambda v: v[2][2].update(index_type=17),
            lambda v: v[2][1].update(status=1),
            lambda v: v[2][1].update(database_id=99),
            lambda v: v[2][1].update(data_table_id=99),
            lambda v: v[2][1].update(rowkey_column_num=3),
        ]
        for mutate in mutations:
            with self.subTest(mutate=mutate):
                self.assert_failure(mutate)

    def test_flags_order_signedness_and_pair_identity_fail(self):
        mutations = [
            lambda v: v[2][1]["columns"][1].update(flags=base.DIRECT_FLAG | base.DOC_ID_FLAG),
            lambda v: v[2][1]["columns"][1].update(position=1),
            lambda v: v[2][1]["columns"][1].update(type=base.UINT_TYPE),
            lambda v: v[2][2]["columns"][0].update(id=99),
            lambda v: v[2][1]["columns"][0].update(flags=base.WORD_FLAG | base.DIRECT_FLAG),
        ]
        for mutate in mutations:
            with self.subTest(mutate=mutate):
                self.assert_failure(mutate)

    def test_base_source_and_word_metadata_fail(self):
        mutations = [
            lambda v: v[1][0].update(id=99),
            lambda v: v[1][3].update(flags=base.DOC_ID_FLAG),
            lambda v: v[1][4].update(flags=base.WORD_FLAG),
            lambda v: v[1][1].update(collation=46),
            lambda v: v[1][4].update(length=100),
            lambda v: v[2][1]["columns"][0].update(length=100),
        ]
        for mutate in mutations:
            with self.subTest(mutate=mutate):
                self.assert_failure(mutate)

    def test_cross_family_word_reuse_and_swap_fail(self):
        for swap in (False, True):
            values = fixture("NS")
            for aux_row in values[2]:
                if aux_row["index_type"] in {13, 14}:
                    word = next(col for col in aux_row["columns"] if col["flags"] & base.WORD_FLAG)
                    if word["id"] == 20:
                        word["id"] = 21
                    elif swap:
                        word["id"] = 20
            with self.subTest(swap=swap), self.assertRaises(base.ProbeFailure):
                resolve_fixture(values)

    def test_generated_expression_missing_malformed_wrong_or_reordered_fails(self):
        invalid = [None, "", "00GG", "0", "FF", "57 4F", "574F\n",
                   "WORD_SEGMENT(body_n)".encode().hex(),
                   "WORD_SEGMENT(`body_n`);SELECT 1".encode().hex(),
                   "WORD_SEGMENT(`body_n` + 1)".encode().hex(),
                   "OTHER(`body_n`)".encode().hex(), expression_hex("body_s"),
                   expression_hex("body_n", "body_n"), expression_hex("body_s", "body_n")]
        for encoded in invalid:
            values = fixture("N")
            word = next(col for col in values[1] if col["flags"] & base.WORD_FLAG)
            word["cur_default_value_hex"] = encoded
            with self.subTest(encoded=encoded), self.assertRaises(base.ProbeFailure):
                resolve_fixture(values)

    def test_show_source_missing_duplicate_or_wrong_order_fails(self):
        mutations = [
            lambda v: v[3].pop(0),
            lambda v: v[3].append(v[3][0]),
            lambda v: v[3].__setitem__(0, show_row("docs", "n1", 1, "body_s")),
            lambda v: v[3].__setitem__(0, show_row("other", "n1", 1, "body_n")),
        ]
        for mutate in mutations:
            with self.subTest(mutate=mutate):
                self.assert_failure(mutate)

    def test_generated_doc_can_coexist_but_cannot_replace_native_source(self):
        self.assertTrue(resolve_fixture(self.values).verified)
        values = deepcopy(self.values)
        for aux_row in values[2][1:3]:
            doc = next(col for col in aux_row["columns"] if col["flags"] & base.DIRECT_FLAG)
            doc.update(id=19, type=base.VARCHAR_TYPE, length=16,
                       collation=base.BINARY_COLLATION, flags=base.DOC_ID_FLAG)
        with self.assertRaises(base.ProbeFailure):
            resolve_fixture(values)

    def test_sequence_mapping_missing_duplicate_and_native_unexpected_fail(self):
        self.assert_failure(lambda v: v[2].pop(-1))
        self.assert_failure(lambda v: v[2].append({**deepcopy(v[2][-1]), "id": 998}))
        native = fixture("NN")
        native[2].append(aux(999, 100, "__idx_100_fts_rowkey_doc", 11, (), status=2))
        with self.assertRaises(base.ProbeFailure):
            resolve_fixture(native)
        hidden = hidden_fixture()
        hidden[2].extend((
            aux(997, 100, "__idx_100_fts_rowkey_doc", 11, (), status=2),
            aux(998, 100, "__idx_100_fts_doc_rowkey", 12, (), status=2)))
        with self.assertRaises(base.ProbeFailure):
            resolve_fixture(hidden)

    def test_unsupported_global_pairs_are_coverage_boundaries(self):
        for inverse_type, docword_type in ((16, 17), (19, 20)):
            values = fixture("N")
            values[2][1].update(index_type=inverse_type)
            values[2][2].update(index_type=docword_type)
            with self.subTest(pair=(inverse_type, docword_type)), self.assertRaises(base.CoverageBoundary):
                resolve_fixture(values)

    def test_unsupported_pair_contradictions_remain_failures(self):
        mutations = [
            lambda v: v[2].pop(2),
            lambda v: v[2].append({**deepcopy(v[2][2]), "id": 999}),
            lambda v: v[2][2].update(index_type=14),
            lambda v: v[2][2].update(name="__idx_100_wrong_fts_doc_word"),
            lambda v: v[2][2].update(status=1),
            lambda v: v[2][1].update(status=1),
            lambda v: v[2][2].update(rowkey_column_num=1),
        ]
        for inverse_type, partner_type in ((16, 17), (19, 20)):
            for mutate in mutations:
                values = fixture("N")
                values[2][1]["index_type"] = inverse_type
                values[2][2]["index_type"] = partner_type
                mutate(values)
                with self.subTest(pair=inverse_type, mutate=mutate), self.assertRaises(base.ProbeFailure):
                    resolve_fixture(values)

    def test_native_composite_and_malformed_sequence_primary_keys_fail(self):
        native = fixture("N")
        native[1].append(column(30, "pk2", position=2, obj_type=base.INT_TYPE,
                                nullable=0, collation=base.BINARY_COLLATION))
        with self.assertRaises(base.ProbeFailure):
            resolve_fixture(native)
        for mutate in (
                lambda v: v[1].append(column(30, "pk2", position=3,
                                              obj_type=base.INT_TYPE, nullable=0,
                                              collation=base.BINARY_COLLATION)),
                lambda v: v[1][0].update(nullable=1),
                lambda v: v[1][0].update(flags=base.WORD_FLAG)):
            values = fixture("S")
            mutate(values)
            with self.subTest(mutate=mutate), self.assertRaises(base.ProbeFailure):
                resolve_fixture(values)

    def test_hidden_increment_aux_and_base_contract_fail_closed(self):
        mutations = [
            lambda v: [next(col for col in aux_row["columns"]
                            if col["id"] == catalog.HIDDEN_PK_COLUMN_ID).update(id=2)
                       for aux_row in v[2] if aux_row["index_type"] in {13, 14}],
            lambda v: [next(col for col in aux_row["columns"]
                            if col["id"] == catalog.HIDDEN_PK_COLUMN_ID).update(type=base.INT_TYPE)
                       for aux_row in v[2] if aux_row["index_type"] in {13, 14}],
            lambda v: [next(col for col in aux_row["columns"]
                            if col["id"] == catalog.HIDDEN_PK_COLUMN_ID).update(flags=base.DIRECT_FLAG)
                       for aux_row in v[2] if aux_row["index_type"] in {13, 14}],
            lambda v: v[1][0].update(name="wrong_hidden_pk"),
            lambda v: v[1][0].update(position=2),
            lambda v: v[1][0].update(flags=base.DOC_ID_FLAG),
            lambda v: v[1][0].update(hidden=0),
            lambda v: v[1][0].update(collation=45),
        ]
        for mutate in mutations:
            values = hidden_fixture()
            mutate(values)
            with self.subTest(mutate=mutate), self.assertRaises(base.ProbeFailure):
                resolve_fixture(values)

    def test_copy_source_identity_residue_fails(self):
        source_values = fixture("NS", base_id=100)
        destination = fixture("NS", base_id=500)
        source_ids = catalog.SourceIdentities(
            100, frozenset(aux_row["id"] for aux_row in source_values[2]),
            frozenset(aux_row["name"] for aux_row in source_values[2]))
        variants = []
        same_base = deepcopy(destination)
        same_base[0]["id"] = 100
        variants.append(same_base)
        same_aux_id = deepcopy(destination)
        same_aux_id[2][0]["id"] = source_values[2][0]["id"]
        variants.append(same_aux_id)
        same_name = deepcopy(destination)
        same_name[2][0]["name"] = source_values[2][0]["name"]
        variants.append(same_name)
        stale_prefix = deepcopy(destination)
        stale_prefix[2].append(aux(999, 500, "__idx_100_stale", 2, ()))
        variants.append(stale_prefix)
        for values in variants:
            with self.subTest(values=values), self.assertRaises(base.ProbeFailure):
                resolve_fixture(values, source_ids)

    def test_programmer_contract_errors(self):
        base_row, columns, all_aux, show, expected = fixture("N")
        bad = [
            [],
            [expected[0], expected[0]],
            [catalog.ExpectedFamily("bad-name", "native_signed", ("body_n",))],
            [catalog.ExpectedFamily("n1", "invalid", ("body_n",))],
            [catalog.ExpectedFamily("n1", "native_signed", ())],
        ]
        for families in bad:
            with self.subTest(families=families), self.assertRaises(ValueError):
                catalog.resolve_multi_fts_families(base_row, columns, all_aux, show, families)

    def test_successfully_read_malformed_metadata_is_failure(self):
        mutations = [
            lambda v: v[0].update(table_type=5),
            lambda v: v[1][0].update(nullable="0"),
            lambda v: v[1][0].update(id=0),
            lambda v: v[2][0].update(rowkey_column_num="0"),
            lambda v: v[2][0].update(columns=({"id": 1},)),
            lambda v: v[2][0].update(columns=None),
            lambda v: v[3].__setitem__(0, tuple(["docs", "1", "n1", 1] + [""] * 8)),
        ]
        for mutate in mutations:
            values = deepcopy(self.values)
            mutate(values)
            with self.subTest(mutate=mutate), self.assertRaises(base.ProbeFailure):
                resolve_fixture(values)


class ReaderTests(unittest.TestCase):
    class FakeClient:
        def __init__(self, answers=None, error=None):
            self.answers = iter(answers or [])
            self.error = error
            self.sql = []

        def run(self, sql):
            self.sql.append(sql)
            if self.error is not None:
                raise self.error
            return next(self.answers)

    @staticmethod
    def column_row(col):
        return [str(col["id"]), col["name"], str(col["position"]),
                str(col["index_position"]), str(col["type"]), str(col["length"]),
                str(col["nullable"]), str(col["hidden"]), str(col["collation"]),
                str(col["flags"]), str(col["schema_version"])]

    def test_reader_uses_existing_safe_sql_and_preserves_all_aux(self):
        values = fixture("N")
        base_row, columns, all_aux, show, _expected = values
        aux_rows = []
        for aux_row in all_aux:
            prefix = [str(aux_row["id"]), aux_row["name"], str(aux_row["database_id"]),
                      str(aux_row["data_table_id"]), str(aux_row["table_type"]),
                      str(aux_row["status"]), str(aux_row["index_type"]),
                      str(aux_row["rowkey_column_num"]), str(aux_row["schema_version"])]
            if aux_row["columns"]:
                aux_rows.extend(prefix + self.column_row(col) for col in aux_row["columns"])
            else:
                aux_rows.append(prefix + ["NULL"] * 11)
        client = self.FakeClient((
            [[str(base_row["id"]), str(base_row["database_id"]), base_row["name"], "0", "1"]],
            [self.column_row(col) + [col.get("cur_default_value_hex", "NULL")]
             for col in columns], aux_rows, [list(row) for row in show]))
        snapshot = catalog.read_multi_fts_catalog(client, "probe_db", "docs")
        self.assertEqual(len(snapshot.base_columns), len(columns))
        self.assertEqual(len(snapshot.all_aux), len(all_aux))
        self.assertIn(base.sql_text("probe_db"), client.sql[0])
        self.assertIn(base.sql_text("docs"), client.sql[0])
        self.assertIn("WHERE table_id=100", client.sql[1])
        self.assertIn("HEX(cur_default_value_v2)", client.sql[1])
        self.assertTrue(catalog.resolve_multi_fts_families(
            snapshot.base_row, snapshot.base_columns, snapshot.all_aux,
            snapshot.show_index_rows, values[4]).verified)
        self.assertIn("a.database_id=10 AND a.data_table_id=100", client.sql[2])
        self.assertIn("LEFT JOIN oceanbase.__all_column", client.sql[2])
        self.assertEqual(client.sql[3], "SHOW INDEX FROM `probe_db`.`docs`")
        self.assertNotIn("?", "\n".join(client.sql))

        pending_client = self.FakeClient((
            [[str(base_row["id"]), str(base_row["database_id"]), base_row["name"], "0", "1"]],
            [self.column_row(col) + [col.get("cur_default_value_hex", "NULL")]
             for col in columns], aux_rows))
        pending = catalog.read_multi_fts_catalog(
            pending_client, "probe_db", "docs", include_show_index=False)
        self.assertEqual(pending.show_index_rows, ())
        self.assertEqual(len(pending_client.sql), 3)
        self.assertFalse(any(sql.startswith("SHOW INDEX") for sql in pending_client.sql))

        with self.assertRaises(ValueError):
            catalog.read_multi_fts_catalog(
                self.FakeClient(), "probe_db", "docs", include_show_index=0)

    def test_unreadable_catalog_is_boundary_but_malformed_success_is_failure(self):
        with self.assertRaises(base.CoverageBoundary):
            catalog.read_multi_fts_catalog(
                self.FakeClient(error=base.ProbeFailure("denied")), "probe_db", "docs")
        with self.assertRaises(base.ProbeFailure):
            catalog.read_multi_fts_catalog(self.FakeClient(answers=([[]],)), "probe_db", "docs")


if __name__ == "__main__":
    unittest.main()
