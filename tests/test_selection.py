import sys
import unittest
from pathlib import Path
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fakes import FakeEntity
from filter_engine import (assess_selection, ensure_unique_element_globalids,
                           find_matching_materials, parse_materials)


class ParseMaterialsTests(unittest.TestCase):
    def test_multiple_names_and_dedupe(self):
        self.assertEqual(parse_materials('  Stahlbeton Schweiz;Beton C30/37\nSTAHLBETON SCHWEIZ'),
                         ['Stahlbeton Schweiz', 'Beton C30/37', 'STAHLBETON SCHWEIZ'])

    def test_case_variant_names_remain_separate(self):
        self.assertEqual(parse_materials('Concrete; concrete\nCONCRETE;Concrete'),
                         ['Concrete', 'concrete', 'CONCRETE'])

    def test_cli_lists_split_using_gui_rules(self):
        self.assertEqual(parse_materials([' Concrete;Steel ', 'Brick\nCONCRETE', ' Insulation ; steel']),
                         ['Concrete', 'Steel', 'Brick', 'CONCRETE', 'Insulation', 'steel'])


class FindMatchingMaterialsTests(unittest.TestCase):
    def test_exact_matching_case_sensitive(self):
        a = FakeEntity(1, 'IfcMaterial', Name='Stahlbeton Schweiz')
        self.assertEqual(find_matching_materials([a], {'Stahlbeton Schweiz'}), {'Stahlbeton Schweiz'})
        self.assertFalse(find_matching_materials([a], {'stahlbeton schweiz'}))
        self.assertFalse(find_matching_materials([a], {'stahlbeton'}))

    def test_matching_materials_does_not_fold_case(self):
        e = FakeEntity(1, 'IfcMaterial', Name='Concrete')
        self.assertEqual(find_matching_materials([e], {'Concrete'}), {'Concrete'})
        self.assertEqual(find_matching_materials([e], {'concrete'}), set())

    def test_composite_material_or(self):
        m1 = FakeEntity(1, 'IfcMaterial', Name='Stahlbeton Schweiz')
        m2 = FakeEntity(2, 'IfcMaterial', Name='Abdichtung')
        layer1 = FakeEntity(3, 'IfcMaterialLayer', refs=(m1, 0.4), Name=None)
        layer2 = FakeEntity(4, 'IfcMaterialLayer', refs=(m2, 0.01), Name=None)
        layers = FakeEntity(5, 'IfcMaterialLayerSet', refs=((layer1, layer2),), Name=None)
        self.assertEqual(find_matching_materials([layers], {'Abdichtung'}), {'Abdichtung'})
        self.assertEqual(find_matching_materials([layers], {'Abdichtung', 'Stahlbeton Schweiz'}),
                         {'Abdichtung', 'Stahlbeton Schweiz'})

    def test_cycle(self):
        obj = FakeEntity(4, 'IfcMaterialLayerSet', Name=None)
        obj.refs = (obj,)
        self.assertFalse(find_matching_materials([obj], {'a'}))


class InputSafetyTests(unittest.TestCase):
    def test_rejects_duplicate_element_global_ids(self):
        objects = [Mock(GlobalId='A' * 22), Mock(GlobalId='A' * 22)]
        with self.assertRaisesRegex(ValueError, 'Duplicate IfcElement.GlobalId'):
            ensure_unique_element_globalids(objects)

    def test_accepts_unique_element_global_ids(self):
        ensure_unique_element_globalids([Mock(GlobalId='A' * 22), Mock(GlobalId='B' * 22)])


class AssessSelectionTests(unittest.TestCase):
    def test_empty_material_selection_aborts_and_suggests_name(self):
        with self.assertRaisesRegex(ValueError, 'Similar material names.*Stahlbeton Schweiz'):
            assess_selection(set(), [], ['Stahlbeton Schweitz'], ['Stahlbeton Schweiz'])

    def test_empty_material_selection_aborts_even_if_no_known_names(self):
        with self.assertRaisesRegex(ValueError, 'No IFC elements match'):
            assess_selection(set(), [], ['No material'], [])

    def test_typo_in_case_only_aborts_with_exact_suggestion(self):
        with self.assertRaisesRegex(ValueError, r'Similar material names:.*concrete.*Concrete'):
            assess_selection(set(), [], ['concrete'], ['Concrete'])

    def test_partial_material_selection_warns_and_continues(self):
        log = []
        unmatched = assess_selection({12}, [{'matched_materials': 'Concrete'}],
                                     ['Concrete', 'Steel'], ['Concrete', 'Steel'], log.append)
        self.assertEqual(unmatched, ['Steel'])
        self.assertIn('Steel', log[0])

    def test_case_sensitive_name_match(self):
        log = []
        self.assertEqual(assess_selection({1}, [{'matched_materials': 'Concrete'}],
                                          ['CONCRETE'], ['Concrete'], log.append), ['CONCRETE'])
        self.assertIn('Concrete', log[0])

    def test_partial_case_mismatch_is_warned_not_ignored(self):
        messages = []
        unmatched = assess_selection({10}, [{'matched_materials': 'Concrete'}],
                                     ['Concrete', 'CONCRETE'], ['Concrete'], messages.append)
        self.assertEqual(unmatched, ['CONCRETE'])
        self.assertIn('Concrete', messages[0])


if __name__ == '__main__':
    unittest.main()
