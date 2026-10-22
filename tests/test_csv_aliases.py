import unittest
from store import parse_csv, RuleError


class CsvLayoutTests(unittest.TestCase):
    def test_team_export_keeps_address_and_location(self):
        rows, errors = parse_csv(b'Business,Director,Location,Address,Phone\nExample LLC,,"Example City, IN 47106",101 Example St,(202) 555-0101\n')
        self.assertEqual(errors, [])
        self.assertEqual(rows, [(2, 'Example LLC', ['+12025550101'], '101 Example St, Example City, IN 47106', '', '', '')])

    def test_blank_address_keeps_full_location(self):
        rows, errors = parse_csv(b'Business,Director,Location,Address,Phone\nExample LLC,,101 Example St,,+12025550101\n')
        self.assertEqual(errors, [])
        self.assertEqual(rows[0][3], '101 Example St')

    def test_missing_phones_explained_without_dropping_valid_rows(self):
        rows, errors = parse_csv(b'Business,Phone\nMissing LLC,\nValid LLC,+12025550101\n')
        self.assertEqual(len(rows), 1)
        self.assertEqual(errors, ['Row 2: Missing phone number — row skipped'])

    def test_ambiguous_alias_columns_rejected(self):
        with self.assertRaises(RuleError):
            parse_csv(b'Business,business_name,Phone\nOne,Two,+12025550101\n')

    def test_original_template_still_works(self):
        rows, errors = parse_csv(b'business_name,phone,address,city,state,postcode\nExample,+12025550101,101 Example St,Example City,IN,47106\n')
        self.assertEqual(errors, [])
        self.assertEqual(rows[0][3], '101 Example St, Example City, IN, 47106')


if __name__ == '__main__':
    unittest.main()
