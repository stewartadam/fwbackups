import shlex
import unittest

import fwbackups


class EscapeQuotesTests(unittest.TestCase):
    TEXT = """it's a "quoted" name"""

    def test_single_quotes(self):
        escaped = fwbackups.escapeQuotes(self.TEXT)
        self.assertEqual(shlex.split("'%s'" % escaped), [self.TEXT])


if __name__ == '__main__':
    unittest.main()
