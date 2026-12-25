#!/usr/bin/env python3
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
# Foundation, Inc., 51 Franklin St, Fifth Floor, Boston, MA  02110-1301  USA
"""
Prints the version declared in fwbackups/__init__.py, for meson.build.

Reads the file instead of importing it, so that building does not need the
dependencies of fwbackups.
"""
import os
import re
import sys

SOURCE = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'fwbackups', '__init__.py')

with open(SOURCE, encoding='utf-8') as source:
    version = re.search(r'^__version__ = "([^"]+)"$', source.read(), re.M)
if not version:
    sys.exit('No __version__ = "..." line in fwbackups/__init__.py')
print(version[1])
