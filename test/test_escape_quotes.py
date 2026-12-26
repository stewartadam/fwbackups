import shlex
import unittest

import fwbackups


class EscapeQuotesTests(unittest.TestCase):
    TEXT = """it's a "quoted" name"""

    def test_single_quotes(self):
        escaped = fwbackups.escapeQuotes(self.TEXT, 1)
        self.assertEqual(shlex.split("'%s'" % escaped), [self.TEXT])

    def test_double_quotes(self):
        escaped = fwbackups.escapeQuotes('a "quoted" name', 2)
        self.assertEqual(escaped, 'a \\"quoted\\" name')
        self.assertEqual(shlex.split('"%s"' % escaped), ['a "quoted" name'])

    def test_double_quotes_leave_single_quotes(self):
        self.assertEqual(fwbackups.escapeQuotes(self.TEXT, 2), """it's a \\"quoted\\" name""")

    def test_both(self):
        self.assertEqual(fwbackups.escapeQuotes(self.TEXT, 3), """it'\\''s a \\"quoted\\" name""")

    def test_unknown_kind(self):
        with self.assertRaises(ValueError):
            fwbackups.escapeQuotes(self.TEXT, 4)


if __name__ == '__main__':
    unittest.main()
