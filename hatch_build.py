"""Compiles the translations when a wheel of fwbackups is built. Needs msgfmt, from gettext.

Hatchling runs this by itself, so there is no need to start it by hand.
"""
import os
import subprocess
import tempfile

from hatchling.builders.hooks.plugin.interface import BuildHookInterface

APP_ID = 'com.diffingo.fwbackups'


class CustomBuildHook(BuildHookInterface):
    def initialize(self, version, build_data):
        # An editable install, such as the one "uv sync" makes, runs from the source tree
        if version == 'editable':
            return
        self.output = tempfile.TemporaryDirectory(prefix='fwbackups-build-')
        po = os.path.join(self.root, 'po')

        with open(os.path.join(po, 'LINGUAS'), encoding='utf-8') as fh:
            languages = fh.read().split()
        for language in languages:
            catalog = os.path.join(self.output.name, f'{language}.mo')
            subprocess.run(['msgfmt', '-o', catalog, os.path.join(po, f'{language}.po')], check=True)
            build_data['force_include'][catalog] = f'fwbackups/locale/{language}/LC_MESSAGES/fwbackups.mo'

        for kind, name, folder in (('--desktop', f'{APP_ID}.desktop', 'applications'),
                                   ('--xml', f'{APP_ID}.metainfo.xml', 'metainfo')):
            translated = os.path.join(self.output.name, name)
            template = os.path.join(self.root, 'data', f'{name}.in')
            subprocess.run(['msgfmt', kind, f'--template={template}', '-d', po, '-o', translated], check=True)
            build_data['shared_data'][translated] = f'share/{folder}/{name}'

    def finalize(self, version, build_data, artifact_path):
        if version != 'editable':
            self.output.cleanup()
