# Copyright (C) 2026 Stewart Adam
# This file is part of fwbackups.

# fwbackups is free software; you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation; either version 2 of the License, or
# (at your option) any later version.

# fwbackups is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.

# You should have received a copy of the GNU General Public License
# along with fwbackups; if not, write to the Free Software
"""
Checks that the messages in the source code can be translated.

xgettext collects the text between the brackets of _(), and the translation is looked
up by that same text. Values must therefore be filled in after the lookup:

    _('Error: %s') % error      # translated
    _('Error: %s' % error)      # looks up 'Error: disk full', which has no translation

Ruff's INT rules look for the same mistake, but miss it when text is added after the %.
"""
import ast
import pathlib
from xml.etree import ElementTree

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent


def is_fixed_text(node):
    """Whether node is a string, or several strings joined by +"""
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        return is_fixed_text(node.left) and is_fixed_text(node.right)
    return isinstance(node, ast.Constant) and isinstance(node.value, str)


def untranslatable_calls(source):
    """Returns the line numbers of _() calls whose text isn't fixed"""
    return [node.lineno for node in ast.walk(ast.parse(source))
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == '_'
            and not (len(node.args) == 1 and is_fixed_text(node.args[0]))]


@pytest.mark.parametrize('call, line_numbers', [
    ("_('Error: %s') % error", []),
    ("_('Error: {error}').format(error=error)", []),
    ("_('One line\\n' + 'and another')", []),
    ("_('Error: %s' % error)", [1]),
    ("_('Error: {error}'.format(error=error))", [1]),
    ("_(f'Error: {error}')", [1]),
    ("_('Error: %s' % error + '\\nPlease try again.')", [1]),
    ("_(error)", [1]),
])
def test_check(call, line_numbers):
    assert untranslatable_calls(call) == line_numbers


def test_values_are_filled_in_after_translating():
    files = sorted([*ROOT.glob('fwbackups/**/*.py'), *ROOT.glob('bin/*.py')])
    assert files
    found = [f'{path.relative_to(ROOT)}:{line}' for path in files
             for line in untranslatable_calls(path.read_text(encoding='utf-8'))]
    assert not found, 'Move the values out of the brackets of _(): ' + ', '.join(found)


def test_templates_name_the_catalog():
    """UILoader does that for the other .ui files. GTK loads the templates by itself."""
    files = [path for path in ROOT.glob('fwbackups/ui/gtk/*.ui') if ElementTree.parse(path).find('template') is not None]
    assert files
    assert [path.name for path in files if ElementTree.parse(path).getroot().get('domain') != 'fwbackups'] == []
