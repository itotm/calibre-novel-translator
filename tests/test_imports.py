import ast
import os
import unittest
from glob import glob
from importlib import import_module


class TestImports(unittest.TestCase):
    """The GUI modules are not exercised by the suite, so at least make
    sure every one of them still imports: a name removed from a module
    that another one still asks for would otherwise only be found when
    calibre loads the plugin."""

    def test_every_module_imports(self):
        package = __name__.rsplit('.', 1)[0].rsplit('.', 1)[0]
        for name in ('ui', 'setting', 'novel', 'text_view', 'cache', 'about',
                     'preset_page', 'components', 'components.settings_form',
                     'engines', 'lib.conversion', 'lib.settings',
                     'lib.presets', 'lib.upgrade', 'lib.book',
                     'lib.host'):
            with self.subTest(module=name):
                import_module('%s.%s' % (package, name))

    def test_the_translation_does_not_need_calibre(self):
        """What a server runs without calibre takes everything of it from
        ``lib.host``, and never a module of the windows."""
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        files = [name for pattern in ('lib/*.py', 'lib/novel/*.py',
                                      'engines/*.py')
                 for name in glob(os.path.join(root, pattern))]
        self.assertGreater(len(files), 20)
        for name in files:
            if os.path.basename(name) in ('host.py', 'conversion.py'):
                continue
            with open(name, encoding='utf-8') as file:
                tree = ast.parse(file.read())
            for node in ast.walk(tree):
                modules = []
                if isinstance(node, ast.Import):
                    modules = [alias.name for alias in node.names]
                elif isinstance(node, ast.ImportFrom):
                    modules = [node.module or '']
                for module in modules:
                    with self.subTest(file=name, module=module):
                        self.assertNotIn(
                            module.split('.')[0],
                            ('calibre', 'calibre_plugins', 'qt',
                             'components', 'conversion'))
