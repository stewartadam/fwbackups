# Copyright (C) 2023 Stewart Adam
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
This file is a slighlty modified version of the yum i18n.py file. Setups up the
fwbackups translation domain and makes _() available.
"""
import gettext
import locale

try:
    from .localedir import LOCALEDIR
except ImportError:  # running from source: use the system's default folder
    LOCALEDIR = None

DOMAIN = 'fwbackups'

# Set the locale according to user preference
locale.setlocale(locale.LC_ALL, '')

# Don't use _() for file names, saved settings or anything else that is read back
# later: the language can change, and cron often runs us without one.
# With fallback, strings are returned as they are if there is no translation.
_ = gettext.translation(DOMAIN, LOCALEDIR, fallback=True).gettext

# GTK translates the .ui files itself, through the C library instead of Python.
# Some Python builds (such as on macOS) can't set it up; the .ui files then stay
# in English.
if LOCALEDIR and hasattr(locale, 'bindtextdomain'):
    locale.bindtextdomain(DOMAIN, LOCALEDIR)
    locale.bind_textdomain_codeset(DOMAIN, 'UTF-8')
