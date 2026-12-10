#!/usr/bin/env bash
# tests/run_tests.sh - Run the test suite against the working tree.
#
# The tests import the plugin as ``calibre_plugins.<import name>``, which
# calibre only resolves for an installed zip. This script makes the
# working tree importable under that name instead, so the tests run on
# the code as it is, without building or installing anything.
#
# Usage:
#   tests/run_tests.sh                    # the whole suite
#   tests/run_tests.sh test_novel.py      # one module, by file name
#   tests/run_tests.sh test_novel.py chunk  # ...and a method name pattern
#   tests/run_tests.sh --live             # the suite, then one real request
#
# ``--live`` is never implied: after the unit tests pass it sends five
# paragraphs to the engine and the model configured in calibre, with the
# key stored there, and prints what came back (see lib.novel.probe_engine).
# It costs a fraction of a cent and a minute, and it is the only test that
# sees what a provider actually does.
#
# The unit tests run on a configuration and a cache directory of their
# own, empty:
# reading the settings may convert them to the layout of this version, and
# a test run must not do that to the ones calibre uses. ``--live`` is a
# second run, on the real ones.
#
# It needs a calibre. In order of preference: the ``calibre-debug`` on
# PATH, the one named in ``$CALIBRE_DEBUG``, or the flatpak
# ``com.calibre_ebook.calibre``.

set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

fail() { printf 'error: %s\n' "$*" >&2; exit 1; }

IMPORT_NAME=$(find . -maxdepth 1 -name 'plugin-import-name-*.txt' \
    -printf '%f\n' | sed 's/^plugin-import-name-//; s/\.txt$//')
[ -n "$IMPORT_NAME" ] || fail "no plugin-import-name-*.txt in $ROOT"

WORK="${TMPDIR:-/tmp}/calibre-plugin-tests-$$"
mkdir -p "$WORK/calibre_plugins" "$WORK/config" "$WORK/cache"
trap 'rm -rf "$WORK"' EXIT
ln -s "$ROOT" "$WORK/calibre_plugins/$IMPORT_NAME"

LIVE=''
ARGS=()
for argument in "$@"; do
    if [ "$argument" = "--live" ]; then
        LIVE=1
    else
        ARGS+=("$argument")
    fi
done

cat > "$WORK/run.py" <<PY
import builtins
import sys
import unittest
from pathlib import Path
from importlib import import_module

# What the zip loader injects into every plugin module.
builtins.load_translations = lambda: None

# calibre resolves ``calibre_plugins.*`` to the installed zips through
# its own finder, so an installed copy of this plugin would shadow the
# working tree. A finder ahead of it points this one name at the tree.
import importlib.abc
import importlib.machinery


class WorkingTreeFinder(importlib.abc.MetaPathFinder):
    package = 'calibre_plugins.$IMPORT_NAME'

    def find_spec(self, name, path, target=None):
        if name != self.package and not name.startswith(self.package + '.'):
            return None
        if not path:  # calibre_plugins.__path__ is an empty list
            path = [sys.argv[1]]
        return importlib.machinery.PathFinder.find_spec(name, path, target)


import calibre_plugins  # noqa: E402  the namespace calibre reserves for plugins
sys.meta_path.insert(0, WorkingTreeFinder())
# calibre-debug has already imported the installed copy while loading
# its plugins; forget it so the imports below go through the finder.
for loaded in [n for n in sys.modules if n == WorkingTreeFinder.package
               or n.startswith(WorkingTreeFinder.package + '.')]:
    del sys.modules[loaded]

# The shell turns --live into this token: calibre-debug would take the
# flag for one of its own.
argv = [a for a in sys.argv if a != 'live-probe']
root = Path(argv[2])
if 'live-probe' in sys.argv:
    # One real request through the configured engine, on request only.
    package = 'calibre_plugins.$IMPORT_NAME'
    translation = import_module(package + '.lib.translation')
    novel = import_module(package + '.lib.novel')
    presets = import_module(package + '.lib.presets')
    settings = import_module(package + '.lib.config').get_config()
    preset = presets.Presets(settings).current
    engine = translation.get_translator(translation.get_engine_class(preset))
    engine.set_source_lang(settings.get('source_lang') or 'English')
    engine.set_target_lang(settings.get('target_lang') or 'Italian')
    print()
    print('Live probe: preset %s, model %s' % (
        preset.name, getattr(engine, 'model', '?')))
    report, reliable = novel.probe_engine(
        engine, translation.get_novel_config(preset), details=True)
    print(report)
    sys.exit(0 if reliable else 1)

filenames = [Path(a).name for a in argv[3:] if a.endswith('.py')]
methods = [a for a in argv[3:] if not a.endswith('.py')]

patterns = filenames or ['test_*.py']
suite = unittest.TestSuite()
for pattern in patterns:
    for path in sorted((root / 'tests').rglob(pattern)):
        module = '.'.join(path.relative_to(root).with_suffix('').parts)
        suite.addTests(unittest.defaultTestLoader.loadTestsFromModule(
            import_module('calibre_plugins.$IMPORT_NAME.' + module)))
if methods:
    filtered = unittest.TestSuite()
    def walk(s):
        for t in s:
            if isinstance(t, unittest.TestSuite):
                walk(t)
            elif any(m in t.id() for m in methods):
                filtered.addTest(t)
    walk(suite)
    suite = filtered

result = unittest.TextTestRunner(verbosity=1).run(suite)
if not result.wasSuccessful():
    sys.exit(1)
PY

# run_calibre <configuration directory, or ''> <argument>...
run_calibre() {
    local config="$1"; shift
    local command=("$WORK/run.py" "$WORK/calibre_plugins" "$ROOT" "$@")
    if command -v calibre-debug > /dev/null; then
        env ${config:+CALIBRE_CONFIG_DIRECTORY="$config"} \
            ${config:+CALIBRE_CACHE_DIRECTORY="$WORK/cache"} \
            QT_QPA_PLATFORM=offscreen calibre-debug -e "${command[@]}"
    elif [ -n "${CALIBRE_DEBUG:-}" ]; then
        env ${config:+CALIBRE_CONFIG_DIRECTORY="$config"} \
            ${config:+CALIBRE_CACHE_DIRECTORY="$WORK/cache"} \
            QT_QPA_PLATFORM=offscreen "$CALIBRE_DEBUG" -e "${command[@]}"
    elif command -v flatpak > /dev/null \
            && flatpak info com.calibre_ebook.calibre > /dev/null 2>&1; then
        flatpak run --filesystem="$WORK" --filesystem="$ROOT" \
            ${config:+--env=CALIBRE_CONFIG_DIRECTORY="$config"} \
            ${config:+--env=CALIBRE_CACHE_DIRECTORY="$WORK/cache"} \
            --env=QT_QPA_PLATFORM=offscreen \
            --command=calibre-debug com.calibre_ebook.calibre \
            -e "${command[@]}"
    else
        fail "no calibre-debug found (PATH, \$CALIBRE_DEBUG or flatpak)"
    fi
}

run_calibre "$WORK/config" "${ARGS[@]}"
if [ -n "$LIVE" ]; then
    run_calibre '' live-probe
fi
